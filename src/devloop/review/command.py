"""``devloop review``: review a pull request in CI, or the current branch locally.

In CI the working directory is the pull request's checkout, read only through Git, and
``--trusted`` is the base branch's checkout: ``devloop.toml``, the lenses and the review
feedback come from there, never from the pull request. A local review prints the summary
and each finding instead of posting, and needs only the reviewer's API key. When it ran to
a result and a model was asked, it records that in the clone's git folder
(:mod:`devloop.local_review`), which the pre-push guard reads; a review that failed, was
refused or sent nothing records nothing.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from devloop import github_client as hc
from devloop import local_review
from devloop.config import BUILT_IN_REVIEWERS, Config, ConfigError, load_config
from devloop.review import github
from devloop.review.gitread import run_git
from devloop.review.model import Effort, ReviewError, Settings, ThreadMark, Usage
from devloop.review.providers import asker, lens_for, provider_for, resolve
from devloop.review.run import Policy, outcome, run_review
from devloop.review.threads import load_feedback
from devloop.task_store import common_dir

#: The variable ``review.yml`` hands the reviewer's key in, whatever the reviewer.
SHARED_KEY = "DEVLOOP_API_KEY"


#: Set to ``true`` by ``review.yml`` for an outside pull request a maintainer approved.
OUTSIDE = "DEVLOOP_OUTSIDE"
#: Set to ``true`` by ``review.yml`` when a maintainer added the label for one more review.
AGAIN = "DEVLOOP_REVIEW_AGAIN"
#: The name of that label (``review.yml``'s ``again_label`` input), for the status text.
AGAIN_LABEL = "DEVLOOP_AGAIN_LABEL"
DEFAULT_AGAIN_LABEL = "review-again"


def policy(
    config: Config,
    *,
    outside: bool = False,
    again: bool = False,
    again_label: str = DEFAULT_AGAIN_LABEL,
) -> Policy:
    """Return the run policy a project's ``devloop.toml`` sets.

    ``outside`` is whether the pull request is from outside the project: only then does
    ``review.outside_max_chars`` limit what the run may send. ``again`` is whether a
    maintainer asked for one more review with the ``again_label`` label, which lifts
    ``review.max_rounds`` for this run.
    """
    review = config.review
    return Policy(
        max_rounds=review.max_rounds,
        again=again,
        again_label=again_label or DEFAULT_AGAIN_LABEL,
        files=review.files,
        high_effort=review.high_effort,
        blocking=review.blocking_severities,
        routes=review.providers,
        tiers=config.tiers,
        secret_scan=review.secret_scan,
        secret_allow=review.secret_allow,
        max_chars=(review.outside_max_chars or None) if outside else None,
    )


def marker_names(config: Config) -> dict[str, str]:
    """Map every devloop reviewer's marker prefix to its name, for cross-reviewer threads."""
    names = set(BUILT_IN_REVIEWERS) | set(config.review.reviewers)
    names |= {n for tier in config.review.providers.values() for n in tier}
    found: dict[str, str] = {}
    for name in sorted(names):
        try:
            found[f"{name}-finding"] = resolve(name, config.review.reviewers).title
        except ReviewError:
            continue  # a hosted reviewer (greptile) or an incomplete table: no marker of ours
    return found


def review(
    name: str,
    trusted: Path,
    *,
    local: bool = False,
    base: str = "origin/main",
    env: Mapping[str, str] | None = None,
) -> int:
    """Run reviewer ``name``; return 0 when it passed, 1 when the check fails, 2 on bad setup."""
    source = dict(os.environ) if env is None else dict(env)
    try:
        config = load_config(trusted / "devloop.toml")
        reviewer = resolve(name, config.review.reviewers)
        if not source.get(reviewer.key) and source.get(SHARED_KEY):
            source[reviewer.key] = source[SHARED_KEY]  # review.yml passes every key this way
        if local:
            head = run_git(["rev-parse", "HEAD"]).strip()
            fork = run_git(["merge-base", base, head]).strip()
            settings = Settings(source.get(reviewer.key, ""), "", "", "", fork, head)
        else:
            settings = Settings.from_env(reviewer.key, source)
    except (ConfigError, ReviewError, OSError) as error:
        print(f"devloop review: {error}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as error:  # no such base, or not a repository
        print(
            f"devloop review: could not read the branch ({type(error).__name__})", file=sys.stderr
        )
        return 2
    provider = provider_for(reviewer, lens_for(trusted, config.review.lenses_dir, name))
    usage = Usage(run=settings.run_id)
    feedback = load_feedback(
        provider,
        trusted / config.review.feedback if config.review.feedback else None,
        trusted / config.review.lessons if config.review.lessons else None,
        root=trusted,
    )
    for file, lost, reason in feedback.unread:  # run and name it (decision 0026)
        print(
            f"devloop review: warning: {file} {reason}; this review runs without its {lost}",
            file=sys.stderr,
        )
    model = asker(reviewer, provider, settings.api_key, usage)
    asked: list[bool] = []
    findings: list[int] = []

    def ask(prompt: str, effort: Effort) -> str:
        """Ask the model, noting that it was asked."""
        asked.append(True)
        return model(prompt, effort)

    names = marker_names(config)
    budget = hc.Budget()  # one retry budget for the whole run, reads and post
    send = hc.client(budget)
    history = github.History(settings, provider, send)
    run_policy = policy(
        config,
        outside=source.get(OUTSIDE) == "true",
        again=source.get(AGAIN) == "true",
        again_label=source.get(AGAIN_LABEL, ""),
    )
    open_ids: list[set[int]] = []

    def is_open(mark: ThreadMark) -> bool:
        """Return whether an own thread is unresolved, asking GitHub once."""
        if mark.comment_id is None:
            return False
        if not open_ids:
            open_ids.append(github.open_thread_comment_ids(settings, send))
        return mark.comment_id in open_ids[0]

    def post(body: str, comments: list[dict[str, Any]]) -> None:
        """Post the review, or print it for a local run."""
        if not local:
            github.post_review(settings, provider, body, comments, send, budget)
            return
        print(body)
        findings.append(len(comments))
        for comment in comments:
            print(
                f"\n--- {comment['path']}:{comment['line']} ({comment['side']})\n{comment['body']}"
            )

    def run() -> str:
        """Run the review with the CI or the local outside steps."""
        try:
            return run_review(
                settings,
                provider,
                run_policy,
                name=name,
                ask=ask,
                known=set
                if local
                else lambda: github.known_threads(settings, provider, names, send),
                post=post,
                feedback=feedback,
                previous=None if local else history.previous,
                rounds=None if local else history.rounds,
                usage=usage,
                is_open=is_open,
            )
        finally:
            if usage.used():  # a failed review's tokens, and failed attempts, are billed too
                print(usage.line())

    code = outcome(provider, run)
    if local:
        _record(name, settings.head_sha, base, code == 0 and bool(asked), sum(findings))
    return code


def _record(name: str, head: str, base: str, ran: bool, findings: int) -> None:
    """Record a local review that ran to a result, or say why none was recorded."""
    if not ran:
        print(
            f"devloop review: no local review recorded for {head[:12]} "
            "(the review did not complete, or sent nothing to the model)."
        )
        return
    try:
        local_review.write(common_dir(Path.cwd()), head, name, base, findings)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"devloop review: could not record the review of {head[:12]} ({error}).")
        return
    print(
        f"devloop review: recorded the {name} review of {head[:12]} ({findings} finding thread(s))."
    )


def main(argv: Sequence[str]) -> int:
    """Parse ``devloop review`` arguments and run the review."""
    import argparse

    parser = argparse.ArgumentParser(prog="devloop review", description=__doc__)
    parser.add_argument("--provider", required=True, help="the reviewer to run (gemini, ...)")
    parser.add_argument(
        "--trusted", default=".", help="the trusted checkout holding devloop.toml (default: .)"
    )
    parser.add_argument("--local", action="store_true", help="review this branch and print")
    parser.add_argument("--base", default="origin/main", help="local mode's base (origin/main)")
    args = parser.parse_args(list(argv))
    return review(args.provider, Path(args.trusted), local=args.local, base=args.base)
