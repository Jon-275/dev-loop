"""Run one review: route it by tier, ask the model, place each finding, and post.

The steps that touch the outside (the model, the threads, posting, the last review) are
passed in, so a CI run, a local run and the tests share everything else.
"""

from __future__ import annotations

import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from typing import Any

from devloop.review.body import review_body
from devloop.review.gitread import (
    changed_files,
    diff_lines,
    every_changed,
    file_contents,
    renames,
    reviewable_blobs,
    run_git_diff,
    split_diff,
    unshown_files,
)
from devloop.review.increment import increment_note, plan
from devloop.review.markdown import code_place
from devloop.review.model import (
    MAX_FILES,
    Baseline,
    Effort,
    Finding,
    IncompleteReview,
    NotSent,
    Provider,
    ReviewError,
    ReviewNotPosted,
    RoundCapReached,
    Settings,
    ThreadMark,
    Unconfirmed,
    Usage,
)
from devloop.review.parts import review_in_parts
from devloop.review.prompt import is_high_effort, prompt_path
from devloop.review.secrets import find_secrets
from devloop.review.threads import (
    Feedback,
    Suppression,
    anchor,
    is_own_duplicate,
    raised_by_other,
    suppression_for,
)

Ask = Callable[[str, Effort], str]
Post = Callable[[str, list[dict[str, Any]]], None]


@dataclass(frozen=True)
class Policy:
    """What a project's ``[review]`` and ``[tiers]`` decide for this run."""

    files: tuple[str, ...]
    high_effort: tuple[str, ...] = ("*",)
    blocking: tuple[str, ...] = ("P1", "P2")
    #: The reviewer names routed to each tier; an empty map routes every reviewer.
    routes: Mapping[int, tuple[str, ...]] = field(default_factory=dict)
    tiers: Mapping[int, tuple[str, ...]] = field(default_factory=dict)
    #: Refuse to send a diff or a file that holds a likely secret.
    secret_scan: bool = True
    #: Globs of files that are not scanned (test values that only look like keys).
    secret_allow: tuple[str, ...] = ()
    #: The most characters of diff and file contents this run may send, or None for no
    #: limit. Set for an outside pull request a maintainer approved, to bound its cost.
    max_chars: int | None = None
    #: The most reviews this reviewer gives one pull request; 0 is no cap.
    max_rounds: int = 0
    #: A maintainer asked for one more review (the label below), so the cap is not applied.
    again: bool = False
    #: The label that asks for one more review; named in the status of a capped run.
    again_label: str = "review-again"


def pr_tier(paths: Sequence[str], tiers: Mapping[int, tuple[str, ...]]) -> int:
    """Return the pull request's tier: its riskiest file's (1 if any matches tier 1).

    A file matching no ``[tiers]`` glob is tier 2; with no changed file the tier is 2.
    """
    found = [
        1
        if any(fnmatchcase(p, g) for g in tiers.get(1, ()))
        else 3
        if any(fnmatchcase(p, g) for g in tiers.get(3, ()))
        else 2
        for p in paths
    ]
    return min(found, default=2)


def routed(name: str, tier: int, routes: Mapping[int, tuple[str, ...]]) -> bool:
    """Return whether reviewer ``name`` reviews a tier-``tier`` pull request."""
    return not routes or name in routes.get(tier, ())


def run_review(
    settings: Settings,
    provider: Provider,
    policy: Policy,
    *,
    name: str,
    ask: Ask,
    known: Callable[[], set[ThreadMark]],
    post: Post,
    feedback: Feedback | None = None,
    clock: Callable[[], float] = time.monotonic,
    previous: Callable[[], Baseline | None] | None = None,
    usage: Usage | None = None,
    is_open: Callable[[ThreadMark], bool] = lambda mark: False,
    rounds: Callable[[], int] | None = None,
) -> str:
    """Review the pull request and post the result; return what the log should say.

    ``name`` is the reviewer's key in ``policy.routes``. A pull request whose tier routes
    no review to it, or that changes no reviewed file type, passes without a model
    request, and the status says why. Findings
    whose severity is not in ``policy.blocking`` are listed in the summary and get no
    thread. ``is_open`` says whether an own thread is unresolved (asked only for a
    reworded title). ``rounds`` counts the reviews this reviewer has posted on the pull
    request; it is asked only when ``policy.max_rounds`` is set.

    Raises:
        NotSent: a likely secret, or more than an outside pull request may send, is in
            what would be sent; nothing was sent and the check must fail.
        RoundCapReached: the pull request has had ``policy.max_rounds`` reviews; nothing
            was sent and the check must fail.
        IncompleteReview: some changed files could not be reviewed; the partial review,
            naming them, was posted, and the check must still fail.
        ReviewNotPosted: the review was written but GitHub did not take it, or did not
            confirm it; it carries what would have been posted, and the check must fail.
        ReviewError: the review could not be completed; the check must fail.

    """
    every = unshown_files(settings.base_sha, settings.head_sha, ())
    tier = pr_tier(every_changed(settings.base_sha, settings.head_sha), policy.tiers)
    if not routed(name, tier, policy.routes):
        status = f"Not routed: tier {tier} pull requests get no {provider.name} review"
        write_status(status)
        return f"{status}."
    if not settings.api_key:
        raise ReviewError(
            f"{provider.key_name} is not available to this run, so {provider.name} cannot "
            "review it. Set it as a repository secret; Dependabot pull requests also need "
            "it as a Dependabot secret."
        )
    changed = changed_files(settings.base_sha, settings.head_sha, policy.files)
    if not changed:
        write_status("Not reviewed: no reviewed file types changed")
        return f"No reviewed file types changed; nothing for {provider.name} to review."
    span = f"{settings.base_sha}...{settings.head_sha}"
    full_diff = run_git_diff([span, "--", *policy.files])
    baseline = previous() if previous is not None else None
    todo = plan(baseline, settings.base_sha, settings.head_sha, policy.files, full_diff, changed)
    if todo.nothing_new:
        write_status(todo.nothing_new)
        return f"{todo.nothing_new}; {provider.name} posted no review."
    _check_round_cap(provider, policy, rounds)
    increment = todo.increment
    attached = reviewable_blobs(settings.head_sha, todo.paths)[:MAX_FILES]
    contexts = {
        p: f"--- FILE: {prompt_path(p)} ---\n{file_contents(settings.head_sha, p)}"
        for p in attached
    }
    skipped = [path for path in todo.paths if path not in attached]
    unshown = [path for path in every if path not in changed]
    effort: Effort = "high" if is_high_effort(changed, policy.high_effort) else "low"
    learned = Feedback() if feedback is None else feedback
    sections = split_diff(todo.diff)
    for path in todo.paths:  # a changed file the diff has no section for is still sent
        sections.setdefault(path, "")
    notes = learned.notes + (increment_note(increment) if increment else "")
    _check_before_sending(provider, policy, sections, contexts)
    review = review_in_parts(
        provider, ask, effort, sections, contexts, skipped, notes, unshown, clock=clock
    )
    unseen = [p for p in todo.paths if not _shown(sections[p]) and p not in contexts]
    if unseen:  # neither its hunks nor its contents reached the model
        listed = {path for path, _ in review.unreviewed}
        review = replace(
            review,
            unreviewed=review.unreviewed
            + tuple((p, UNSEEN_REASON) for p in unseen if p not in listed),
        )
    marks = known() if review.findings else set()
    repeated: list[Finding] = []
    new: list[Finding] = []
    also_raised: list[tuple[Finding, ThreadMark]] = []
    suppressed: list[tuple[Finding, Suppression]] = []
    summary_only: list[Finding] = []
    for finding in review.findings:
        if is_own_duplicate(provider, finding, marks, is_open):
            repeated.append(finding)
            continue
        other = raised_by_other(provider, finding, marks)
        held = suppression_for(finding, learned)
        if other is not None:
            also_raised.append((finding, other))
            if finding.severity == "P1" and "P1" in policy.blocking:  # always a thread
                new.append(finding)
        elif held is not None:
            suppressed.append((finding, held))
        elif finding.severity not in policy.blocking:
            summary_only.append(finding)
        else:
            new.append(finding)
    placed = _place(provider, new, also_raised, full_diff)
    body = review_body(
        provider,
        review,
        effort,
        len(placed),
        repeated,
        also_raised,
        suppressed,
        base=settings.base_sha,
        increment=increment,
        usage=usage,
        summary_only=summary_only,
    )
    try:
        post(body, placed)
    except ReviewError as error:
        confirmed = not isinstance(error, Unconfirmed)
        status = (
            "Not posted: GitHub did not take the review; see the run"
            if confirmed
            else "Not confirmed: the review may have been posted; see the run"
        )
        kept = unposted(provider, settings.head_sha, body, placed, confirmed=confirmed)
        raise ReviewNotPosted(str(error), status, kept) from None
    if review.unreviewed:
        count = len(review.unreviewed)
        raise IncompleteReview(
            f"{provider.name} posted a partial review with {len(placed)} finding thread(s), "
            f"but {count} of {len(sections)} changed file(s) were not reviewed: "
            + "; ".join(f"{path} ({reason})" for path, reason in review.unreviewed),
            f"Incomplete: {count} of {len(sections)} changed files not reviewed; see the comment",
        )
    done = f"Posted {provider.name} review with {len(placed)} finding thread(s)."
    if increment is not None:
        status = f"Reviewed changes since {increment.since[:12]} (incremental); resolve any threads"
        write_status(status)
        return f"{done} {status}."
    return done


def _check_round_cap(provider: Provider, policy: Policy, rounds: Callable[[], int] | None) -> None:
    """Refuse a review of a pull request this reviewer has reviewed ``max_rounds`` times.

    It runs before anything is read for the prompt, so a refusal sends nothing. With no
    cap (the default), or when a maintainer asked for one more review, nothing is counted.

    Raises:
        RoundCapReached: the cap is reached; the check fails and its status says so.

    """
    if not policy.max_rounds or policy.again or rounds is None:
        return
    done = rounds()
    if done < policy.max_rounds:
        return
    label = " ".join(policy.again_label.split())
    raise RoundCapReached(
        f"Nothing was sent to {provider.name}: it has reviewed this pull request {done} "
        f"time(s), and review.max_rounds is {policy.max_rounds}. This head is not reviewed "
        f"and the check fails. For one more review, a maintainer adds the {label} label "
        "(remove it first if it is already there).",
        f"Not reviewed: cap of {policy.max_rounds} reviews reached ({done} done); "
        f"a maintainer can add the {label} label",
    )


def _check_before_sending(
    provider: Provider,
    policy: Policy,
    sections: Mapping[str, str],
    contexts: Mapping[str, str],
) -> None:
    """Refuse to send a likely secret, or more than an outside pull request may cost.

    Both checks run on exactly what would be sent (each file's diff section and each
    attached file's contents) and before the first request, so a refusal sends nothing.

    Raises:
        NotSent: a likely secret is in what would be sent, or it is over ``max_chars``.

    """
    if policy.secret_scan:
        hits = find_secrets(sections, contexts, policy.secret_allow, header_lines=1)
        if hits:
            files = len({hit.path for hit in hits})
            raise NotSent(
                f"Nothing was sent to {provider.name}: {len(hits)} likely secret(s) in "
                f"{files} file(s): " + "; ".join(str(hit) for hit in hits) + ". Remove each "
                "one, and rotate it if it is real. For a test value that only looks like a "
                "key, add the file to review.secret_allow in devloop.toml.",
                f"Not sent: {len(hits)} likely secret(s) in {files} file(s); see the run",
            )
    if policy.max_chars is not None:
        size = sum(map(len, sections.values())) + sum(map(len, contexts.values()))
        if size > policy.max_chars:
            raise NotSent(
                f"Nothing was sent to {provider.name}: this outside pull request would send "
                f"{size} characters, over review.outside_max_chars ({policy.max_chars}). "
                "Review it by hand, ask for a smaller pull request, or raise the limit.",
                f"Not sent: {size} characters, over the outside limit of {policy.max_chars}",
            )


#: Why a file is unreviewed when the prompt carried neither its hunks nor its contents.
UNSEEN_REASON = "neither its diff nor its contents reached the reviewer (over the file limit)"


def _shown(section: str) -> bool:
    """Return whether a file's diff section shows the reviewer any changed line."""
    return any(line.startswith("@@") for line in section.splitlines())


def _place(
    provider: Provider,
    new: Sequence[Finding],
    also_raised: Sequence[tuple[Finding, ThreadMark]],
    full_diff: str,
) -> list[dict[str, Any]]:
    """Return an inline comment for each new finding, on the pull request's whole diff.

    Raises:
        ReviewError: a finding has no line in the diff to attach to.

    """
    lines = diff_lines(full_diff)  # threads go on the diff GitHub shows
    moved = renames(full_diff)
    comments = [anchor(provider, replace(f, path=moved.get(f.path, f.path)), lines) for f in new]
    notes = {id(f): mark for f, mark in also_raised if f.severity == "P1"}
    for finding, comment in zip(new, comments, strict=True):
        mark = notes.get(id(finding))
        if comment is not None and mark is not None:
            where = f"[{mark.reviewer}'s thread]({mark.url})" if mark.url else mark.reviewer
            comment["body"] += f"\n\n_Also raised by {where}._"
    if any(comment is None for comment in comments):
        raise ReviewError(
            f"{provider.name} reported findings but the diff has no line to attach them to: "
            + "; ".join(f"{f.severity} {f.path}:{f.line} {f.title}" for f in new)
        )
    return [comment for comment in comments if comment is not None]


def annotation(provider: Provider, message: str) -> str:
    """Return a GitHub ``::error`` workflow command for ``message``, escaped onto one line.

    ``%``, carriage returns and newlines are percent-encoded as GitHub requires, so text
    from a model or an API cannot start a second workflow command.
    """
    escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::error title={provider.status_context}::{escaped}"


def write_status(description: str, env: Mapping[str, str] | None = None) -> None:
    """Hand the commit status ``description`` to the workflow through ``$GITHUB_OUTPUT``.

    Only a description built here from counts is written (no path or model text), on one
    line, so it cannot add another output. Without ``GITHUB_OUTPUT`` nothing is written.
    """
    target = (os.environ if env is None else env).get("GITHUB_OUTPUT")
    if not target:
        return
    line = " ".join(description.split())[:140]
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(f"status_description={line}\n")


#: The most bytes of an unposted review written to the step summary (GitHub takes 1 MiB
#: a step, and ``devloop review`` writes nothing else there).
SUMMARY_BYTES = 900_000
#: Of those, the most the summary text may take (its fence can be as long as the text,
#: so it can cost three times this), and the room kept for naming the inline comments
#: that did not fit.
SUMMARY_BODY_BYTES = 250_000
SUMMARY_NAMES_BYTES = 20_000
_BACKTICK_RUN = re.compile(r"`+")


def _encodable(text: str) -> str:
    """Return ``text`` with anything UTF-8 cannot hold (a lone surrogate) replaced."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _as_text(text: str) -> str:
    """Return ``text`` in a code fence it cannot close: shown as written, never rendered.

    On a pull request each comment has its own box. On the run page everything shares
    one, so text from a model is fenced: it cannot add a heading, open HTML that runs
    through the rest of the page, or pass for another entry.
    """
    longest = max((len(run) for run in _BACKTICK_RUN.findall(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def unposted(
    provider: Provider,
    head: str,
    body: str,
    comments: Sequence[Mapping[str, Any]],
    *,
    confirmed: bool,
) -> str:
    """Return what would have been posted, as Markdown for the run's step summary.

    ``body`` and the comments are the text devloop built to post, never the model's raw
    reply. Each is shown as text in a code fence, and each place through
    :func:`code_place`, so neither a file name nor model text is rendered as Markdown.
    ``confirmed`` says GitHub is known not to hold the summary; otherwise it may.

    The result is at most :data:`SUMMARY_BYTES` of UTF-8. A summary over
    :data:`SUMMARY_BODY_BYTES` is cut and the bytes left out are counted; inline
    comments that do not fit are counted and named by place, and those there is no room
    to name are counted.
    """
    if confirmed:
        title = f"{provider.name} review: not posted"
        where = (
            f"GitHub did not take this review of `{head}`, so its summary is not on the "
            "pull request. In a review of more than 50 inline comments, some of its "
            "threads may be. A re-run asks the model again; if GitHub refused the review, "
            "it is likely to refuse it again."
        )
    else:
        title = f"{provider.name} review: not confirmed"
        where = (
            f"GitHub did not confirm this review of `{head}`: it, or part of it, may be on "
            "the pull request. A re-run asks the model again, and may post it a second time."
        )
    raw = _encodable(body).encode()
    shown_body = raw[:SUMMARY_BODY_BYTES].decode("utf-8", "ignore")
    cut = len(raw) - len(shown_body.encode())
    parts = [
        f"## {title}\n\n{where}\n\nBelow is what was built to post, shown as text: the "
        f"summary and {len(comments)} inline comment(s).\n\n"
        f"### Summary\n\n{_as_text(shown_body)}\n"
    ]
    if cut:
        parts.append(f"\nThe summary is cut for size: {cut} byte(s) of it are left out.\n")
    if comments:
        parts.append("\n### Inline comments\n")
    size = sum(len(part.encode()) for part in parts)
    room = SUMMARY_BYTES - SUMMARY_NAMES_BYTES
    places = [
        code_place(
            _encodable(str(comment.get("path", ""))),
            line if isinstance(line := comment.get("line"), int) else None,
        )
        for comment in comments
    ]
    shown = 0
    for comment, place in zip(comments, places, strict=True):
        side = "LEFT" if comment.get("side") == "LEFT" else "RIGHT"
        text = _as_text(_encodable(str(comment.get("body", ""))))
        entry = f"\n#### {place} ({side})\n\n{text}\n"
        if size + len(entry.encode()) > room:
            break
        parts.append(entry)
        size += len(entry.encode())
        shown += 1
    left = places[shown:]
    if left:
        named: list[str] = []
        used = 0
        for place in left:
            used += len(place.encode()) + 2
            if used > SUMMARY_NAMES_BYTES - 500:
                break
            named.append(place)
        parts.append(f"\n{len(left)} more inline comment(s) are left out for size")
        if named:
            parts.append(": " + ", ".join(named))
        if len(named) < len(left):
            parts.append(f"; {len(left) - len(named)} of them are not named, for size")
        parts.append(".\n")
    return "".join(parts).rstrip("\n")


def write_summary(text: str, env: Mapping[str, str] | None = None) -> None:
    """Append ``text`` to the run's step summary (``$GITHUB_STEP_SUMMARY``), if there is one.

    The step summary is a file, so nothing in ``text`` is read as a workflow command. A
    summary that cannot be written is said on standard error and changes nothing else:
    the check has already failed.
    """
    target = (os.environ if env is None else env).get("GITHUB_STEP_SUMMARY")
    if not target:
        return
    try:
        with open(target, "a", encoding="utf-8", errors="replace") as handle:
            handle.write(f"{text}\n")
    except OSError as error:
        print(
            "devloop review: the unposted review could not be written to the step summary "
            f"({type(error).__name__})",
            file=sys.stderr,
        )


def outcome(provider: Provider, review: Callable[[], str]) -> int:
    """Run ``review`` and return 0 when it was posted, 1 when the check must fail.

    A failure is one ``::error`` annotation, never a traceback; an incomplete review
    also hands the workflow its status description (:func:`write_status`). A review
    that could not be posted does too, and what would have been posted goes to the
    run's step summary (:func:`write_summary`), never to standard output.
    """
    try:
        print(review())
    except ReviewError as error:
        print(annotation(provider, str(error)))
        if isinstance(error, ReviewNotPosted):
            write_summary(error.kept)  # first: a status that cannot be written must not lose it
        if isinstance(error, IncompleteReview | NotSent | ReviewNotPosted):
            try:
                write_status(error.status)
            except OSError as failed:  # the workflow then posts its own failure status
                print(
                    f"devloop review: the status could not be handed over "
                    f"({type(failed).__name__})",
                    file=sys.stderr,
                )
        return 1
    return 0
