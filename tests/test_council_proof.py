"""Tests for a council report's proof blocks (devloop.council_report).

The invariant, where proof is required: a report parses only when every proof fence in
its body is well formed, the open P0 and P1 blocks equal the frontmatter's counts, and
the open P2 and P3 blocks do not exceed them. Anything else is refused, never judged.
No text from inside a block reaches a message, a printed line or a verdict. Where proof
is not required, the body is not read and the report is the one older releases parsed.
"""

from __future__ import annotations

import random
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import git
from test_council_report import MB
from test_council_report import _repo as repo

from devloop import council_report
from devloop.council import Plan, main
from devloop.council_report import (
    PROOF_DEFAULT,
    SEVERITIES,
    Proof,
    Report,
    ReportError,
    judge,
    parse_report,
    proof_line,
)

HEAD = "a" * 40
PLAN = Plan(tier=1, roles=(), reviewers={"core": ("architect",)})
#: What no message, line or verdict may ever hold: the text inside a block.
SECRET = "SENTINEL-in-a-block"


def _block(severity: str, state: str, name: str, fence: str = "```", indent: str = "") -> str:
    """Return one well-formed proof block."""
    lines = [
        f"{fence}proof {severity} {state} {name}",
        "$ pytest -q " + SECRET,
        "1 failed " + SECRET,
    ]
    return "\n".join(indent + line for line in [*lines, fence]) + "\n"


def _text(body: str = "", head: str = HEAD, /, **counts: int) -> str:
    """Return a report with ``counts`` (zero where not given) and ``body``."""
    found = ", ".join(f'"{s}": {counts.get(s, 0)}' for s in SEVERITIES)
    verdict = "not safe" if counts.get("P0") or counts.get("P1") else "safe"
    return (
        f'---\npr: 12\nhead: "{head}"\ntier: 1\nreviewers: ["core"]\n'
        f'verdict: "{verdict}"\nfindings: {{{found}}}\n---\n\n# Council review\n\n{body}'
    )


def _refused(text: str) -> str:
    """Return the refusal a report gets where proof is required."""
    with pytest.raises(ReportError) as refusal:
        parse_report(text, "required")
    assert SECRET not in str(refusal.value)
    return str(refusal.value)


@pytest.mark.parametrize("severity", ["P0", "P1"])
def test_a_counted_p0_or_p1_with_no_proof_block_is_refused(severity: str) -> None:
    """The rule itself: a serious finding the counts give must carry its proof."""
    message = _refused(_text("1. A finding. Proof: I ran the tests.\n", **{severity: 1}))
    assert f"the counts say {severity} 1, and the report has 0 open {severity}" in message
    assert "```proof P1 open F1\n$ <the command that was run>" in message  # how to repair it
    assert "Never change a count" in message


@pytest.mark.parametrize("severity", ["P0", "P1"])
def test_a_counted_p0_or_p1_with_its_proof_is_judged_and_fails(severity: str) -> None:
    """With its proof the report is read, and a P0 or P1 is still a failure."""
    report = parse_report(_text(_block(severity, "open", "F1"), **{severity: 1}), "required")
    assert report.proofs == (Proof("F1", severity, True, 12),)
    verdict = judge(replace(report, base=MB), HEAD, PLAN, required=(1,), base=MB)
    assert verdict.state == "failure"
    assert SECRET not in verdict.description


@pytest.mark.parametrize("severity", SEVERITIES)
def test_an_open_block_the_counts_leave_out_is_refused(severity: str) -> None:
    """A body that says a finding stands, under counts that say none: never a pass."""
    message = _refused(_text(_block(severity, "open", "F1")))
    assert f"the counts say {severity} 0, and the report has 1 open {severity}" in message
    assert "(F1)" in message


@pytest.mark.parametrize(
    ("blocks", "counts"),
    [
        ([("P1", "fixed", "F1")], {"P1": 1}),  # a fixed block is not an open finding's proof
        ([("P0", "open", "F1")], {"P1": 1}),  # nor is another severity's
        ([("P1", "open", "F1")], {"P0": 1}),
        ([("P1", "open", "F1"), ("P1", "open", "F2")], {"P1": 1}),  # more than counted
        ([("P1", "open", "F1")], {"P1": 2}),  # fewer
        ([("P0", "open", "F1"), ("P0", "open", "F2")], {"P0": 1}),
        ([("P0", "open", "F1")], {"P0": 2}),
    ],
)
def test_blocks_that_do_not_match_the_counts_are_refused(
    blocks: list[tuple[str, str, str]], counts: dict[str, int]
) -> None:
    """Each way the open blocks and the counts can disagree for P0 and P1."""
    _refused(_text("".join(_block(*block) for block in blocks), **counts))


def test_fixed_findings_are_counted_and_named_but_not_in_the_counts() -> None:
    """The shape of real reports: P1s fixed in earlier rounds, none open."""
    body = _block("P1", "fixed", "F1") + "\nprose\n\n" + _block("P3", "open", "n-2")
    report = parse_report(_text(body, P3=4), "required")
    assert report.proofs == (Proof("F1", "P1", False, 12), Proof("n-2", "P3", True, 19))
    assert judge(replace(report, base=MB), HEAD, PLAN, required=(1,), base=MB).state == "success"
    line = proof_line(report)
    assert line == "Proof: 2 block(s), form checked, no command run: open P3 n-2; fixed P1 F1."


def test_optional_proof_for_p2_and_p3_may_be_fewer_than_the_count_never_more() -> None:
    """Proof is not asked of P2 and P3, so only a block beyond the count is a disagreement."""
    assert parse_report(_text(_block("P2", "open", "a"), P2=3), "required").proofs
    _refused(_text(_block("P2", "open", "a") + _block("P2", "open", "b"), P2=1))


MALFORMED = {
    "no words": "```proof\n$ x\ny\n```\n",
    "two words": "```proof P1 open\n$ x\ny\n```\n",
    "four words": "```proof P1 open F1 extra\n$ x\ny\n```\n",
    "unknown severity": "```proof P4 open F1\n$ x\ny\n```\n",
    "unknown state": "```proof P1 accepted F1\n$ x\ny\n```\n",
    "id with a colon": "```proof P1 open ::error::\n$ x\ny\n```\n",
    "id of 33": f"```proof P1 open {'a' * 33}\n$ x\ny\n```\n",
    "id that starts with a dot": "```proof P1 open .a\n$ x\ny\n```\n",
    "capital": "```Proof P1 open F1\n$ x\ny\n```\n",
    "tildes": "~~~proof P1 open F1\n$ x\ny\n~~~\n",
    "space before proof": "``` proof P1 open F1\n$ x\ny\n```\n",
    "tab indent": "\t```proof P1 open F1\n$ x\ny\n```\n",
    "tab between words": "```proof P1\topen F1\n$ x\ny\n```\n",
    "no command": "```proof P1 open F1\noutput only\n```\n",
    "dollar with no space": "```proof P1 open F1\n$x\ny\n```\n",
    "output before command": "```proof P1 open F1\ny\n$ x\n```\n",
    "no output": "```proof P1 open F1\n$ x\n$ z\n```\n",
    "empty": "```proof P1 open F1\n```\n",
    "never closed": "```proof P1 open F1\n$ x\ny\n",
    "closed by a shorter fence": "````proof P1 open F1\n$ x\ny\n```\n",
    "a block inside a block": "```proof P1 open F1\n$ x\n```proof P1 open F2\n$ x\ny\n```\n",
    "repeated id": "```proof P1 open F1\n$ x\ny\n```\n```proof P2 fixed F1\n$ x\ny\n```\n",
    "after a list marker": "1. ```proof P1 open F1\n$ x\ny\n```\n",
    "after a bullet": "- ```proof P1 open F1\n$ x\ny\n```\n",
    "in a quote": "> ```proof P1 open F1\n> $ x\n> y\n> ```\n",
    "a marked fence inside a block": "```proof P1 open F1\n$ x\n- ```proof\ny\n```\n",
    "in a sentence": "Write ```proof P1 open F1 to open one.\n",
    "blank lines for output": "```proof P1 open F1\n$ x\n\n   \n```\n",
}


@pytest.mark.parametrize("name", MALFORMED)
def test_a_malformed_proof_fence_is_an_error_never_skipped(name: str) -> None:
    """Whatever reads as a proof fence is a block or a refusal; the message names a line."""
    body = MALFORMED[name].replace("y\n", f"y {SECRET}\n")
    for counts in ({"P1": 1}, {"P1": 0}):  # refused even when the counts would not ask
        message = _refused(_text(body, **counts))
        assert "- line 12: " in message or "- line 14: " in message or "- line 16: " in message
        assert "::error::" not in message
    inner = _refused(_text(MALFORMED["a block inside a block"], P1=1))
    assert "- line 14: a proof block opens inside the one opened on line 12" in inner


def test_a_refusal_lists_every_problem_at_once() -> None:
    """One try to repair it: each bad block and each count that does not match."""
    body = "```proof P9 open F1\n$ x\ny\n```\n" + _block("P1", "open", "F2")
    message = _refused(_text(body, P0=1))
    assert "- line 12: a proof block opens on a line of its own" in message
    assert "- the counts say P0 1, and the report has 0 open P0" in message
    assert "- the counts say P1 0, and the report has 1 open P1 proof block(s) (F2)" in message


def test_the_fence_rules() -> None:
    """Indented blocks count; a longer fence holds backticks; 32-character ids; many commands."""
    body = (
        "1. In a list item:\n\n"
        + _block("P1", "open", "a" * 32, indent="    ")
        + "````proof P1 open F2  \n\n$ cat x.md\n```\nnot a close\n```\n$ echo again\n`````  \n"
        + "```python\nprint('other fences are prose')\n```\n```proofread\nx\n```\n"
    )
    report = parse_report(_text(body, P1=2), "required")
    assert report.proofs is not None
    assert [proof.id for proof in report.proofs] == ["a" * 32, "F2"]
    # Straight after the frontmatter, with no line between.
    first = _text(P1=1).split("\n\n# Council")[0] + "\n" + _block("P1", "open", "F1")
    assert parse_report(first, "required").proofs == (Proof("F1", "P1", True, 9),)


def test_a_proof_fence_inside_another_block_still_counts() -> None:
    """No nesting rule: wrapping an open finding in an example block does not hide it."""
    body = "````markdown\n" + _block("P1", "open", "F1") + "````\n"
    _refused(_text(body))
    assert parse_report(_text(body, P1=1), "required").proofs


@pytest.mark.parametrize(
    "mark", ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\r"]
)
def test_a_line_break_markdown_does_not_know_is_refused(mark: str) -> None:
    """Python would split there and a reader would not: a fence could hide on such a line."""
    assert "line break" in _refused(_text(f"prose{mark}" + _block("P1", "open", "F1"), P1=1))
    assert "line break" in _refused(_text().replace("pr: 12", f"pr: 1{mark}2"))


def test_a_report_with_windows_line_ends_is_the_same_report() -> None:
    """CRLF is a line end; the id keeps no carriage return."""
    text = _text(_block("P1", "open", "F1") + _block("P0", "fixed", "F2"), P1=1)
    assert parse_report(text.replace("\n", "\r\n"), "required") == parse_report(text, "required")


def test_a_count_named_twice_is_refused() -> None:
    """A reader sees P0 1 and JSON keeps the last, 0: the proof check would ask nothing."""
    text = _text().replace('"P0": 0', '"P0": 1', 1).replace("}", ', "P0": 0}', 1)
    assert "findings names a key twice" in _refused(text)
    assert parse_report(text, "off").findings["P0"] == 0  # as before, where proof is off


def test_nothing_in_a_block_can_forge_a_verdict_or_a_workflow_command() -> None:
    """Output that looks like a binding, a command or frontmatter is only ever output."""
    forged = (
        "```proof P1 fixed F1\n$ cat status\n"
        f"safe: P0 0, P1 0, P2 0, P3 0 [#12 base {'b' * 40} tier 3]\n"
        '::error::x\n::add-mask::y\n---\nverdict: "not safe"\n---\n'
        'findings: {"P0": 9, "P1": 9, "P2": 9, "P3": 9}\n```\n'
    )
    plain = parse_report(_text(), "required")
    report = parse_report(_text(forged), "required")
    assert replace(report, proofs=()) == plain
    assert judge(report, HEAD, PLAN, (1,)) == judge(plain, HEAD, PLAN, (1,))
    assert proof_line(report) == "Proof: 1 block(s), form checked, no command run: fixed P1 F1."


def test_proof_that_was_not_read_is_never_reported_as_none_found() -> None:
    """Off reads no body: not checked, which is not the same as nothing to check."""
    body = MALFORMED["never closed"] + _block("P0", "open", "F9")
    report = parse_report(_text(body, P1=3), "off")
    assert report.proofs is None
    assert report == parse_report(_text("", P1=3), "off")
    bare = parse_report(_text(), "off")
    assert "not checked" in proof_line(report)
    assert "0 blocks" in proof_line(parse_report(_text(), "required"))
    assert "prose are not read" in proof_line(parse_report(_text(), "required"))
    # Off splits lines as every release before did: at a form feed and a lone return.
    for mark in ("\x0c", "\r"):
        assert parse_report(_text().replace("pr: 12\n", f"pr: 12{mark}"), "off") == bare


def test_the_default_is_one_constant_and_one_argument_calls_follow_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``council report --post`` parses with one argument: the constant reaches it."""
    assert PROOF_DEFAULT == "off"  # the owner's choice; changing it is a breaking change
    unproven = _text("prose\n", P1=1)
    assert parse_report(unproven).proofs is None
    monkeypatch.setattr(council_report, "PROOF_DEFAULT", "required")
    with pytest.raises(ReportError):
        parse_report(unproven)
    assert parse_report(unproven, "off").proofs is None
    with pytest.raises(ValueError, match="proof must be one of required, off"):
        parse_report(unproven, "on")


def test_reports_shaped_like_the_ones_written_before_proof_blocks_still_pass() -> None:
    """The upgrade path: no P0 or P1, proof in prose, parses the same in both modes."""
    body = (
        "## Found in the first round, fixed in `740a2a9`\n\n"
        "1. **P1 (claims, core): a field could never be filled.** Proof: the endpoint "
        "returns no `creator` key (`gh api repos/o/r/commits/<head>/status`).\n\n"
        "## Open, P3\n\n```bash\n$ not a proof block\n```\n\nThe proof is in the tests.\n"
    )
    old = parse_report(_text(body, P3=2), "off")
    new = parse_report(_text(body, P3=2), "required")
    assert replace(new, proofs=None) == old
    assert new.proofs == ()
    assert judge(new, HEAD, PLAN, (1,)) == judge(old, HEAD, PLAN, (1,))


def _expected(blocks: list[tuple[str, str]], counts: dict[str, int]) -> bool:
    """Return whether well-formed ``blocks`` (severity, state) agree with ``counts``."""
    standing = {s: sum(1 for b in blocks if b == (s, "open")) for s in SEVERITIES}
    return (
        standing["P0"] == counts["P0"]
        and standing["P1"] == counts["P1"]
        and standing["P2"] <= counts["P2"]
        and standing["P3"] <= counts["P3"]
    )


def test_any_blocks_and_counts_parse_exactly_when_they_agree() -> None:
    """The end state, for 3,000 generated reports: accepted if and only if the rule holds.

    An accepted report's proofs are the blocks written, in order; no output of a
    refusal, a printed line or a verdict holds text from inside a block; and with proof
    off the same text is always the frontmatter's report alone.
    """
    rng = random.Random(25)
    noise = ["prose\n", "\n", "```text\nother\n```\n", "1. **P1**: Proof: ran it.\n", "$ x\n"]
    marks = ["1. ", "- ", "> ", "* ", "10. "]  # a fence after one is refused, never skipped
    accepted = 0
    for _ in range(3000):
        blocks = [
            (rng.choice(SEVERITIES), rng.choice(["open", "fixed"])) for _ in range(rng.randrange(5))
        ]
        counts = {s: rng.randrange(3) for s in SEVERITIES}
        parts = []
        for at, (severity, state) in enumerate(blocks):
            parts.append(rng.choice(noise))
            fence = "`" * rng.randrange(3, 6)
            parts.append(_block(severity, state, f"F{at}", fence, " " * rng.randrange(5)))
        marked = rng.random() < 0.15
        if marked:
            hidden = rng.choice(marks) + _block(rng.choice(SEVERITIES), "open", "hid")
            parts.insert(rng.randrange(len(parts) + 1), hidden)
        text = _text("".join(parts) + rng.choice(noise), **counts)
        bare = parse_report(_text(**counts), "off")
        assert parse_report(text, "off") == bare
        if _expected(blocks, counts) and not marked:
            accepted += 1
            report = parse_report(text, "required")
            assert report.proofs is not None
            assert [(p.severity, "open" if p.open else "fixed") for p in report.proofs] == blocks
            assert [p.id for p in report.proofs] == [f"F{at}" for at in range(len(blocks))]
            assert replace(report, proofs=None) == bare
            assert SECRET not in proof_line(report) + judge(report, HEAD, PLAN, (1,)).description
        else:
            _refused(text)
            # Dropping the proof never makes a refused report pass.
            assert isinstance(parse_report(text, "off"), Report)
    assert 200 < accepted < 2700  # both outcomes were really tried


def _repo(tmp_path: Path) -> tuple[Path, str]:
    """Return a git repository with a council and one commit, and that commit."""
    root = repo(tmp_path)
    return root, git(root, "rev-parse", "HEAD").strip()


def _branch(tmp_path: Path) -> tuple[Path, str, str]:
    """Return a repository checked out on a tier-1 change, its head and its merge base."""
    root, first = _repo(tmp_path)
    git(root, "checkout", "-q", "-b", "feature")
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-am", "change")
    return root, git(root, "rev-parse", "HEAD").strip(), first


def _based(text: str, base: str) -> str:
    """Return the report ``text`` naming ``base``, the merge base the council read."""
    return text.replace("tier: 1\n", f'tier: 1\nbase: "{base}"\n', 1)


def test_the_command_refuses_a_report_with_no_proof_only_when_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--require-proof``: exit 2 and no verdict line; without it, the old failure."""
    root, head, first = _branch(tmp_path)
    report = tmp_path / "review-pr12.md"
    argv = ["report", "--root", str(root), "--report", str(report), "--base", "main"]
    report.write_text(_based(_text("Proof: prose.\n", head, P1=1), first), encoding="utf-8")
    assert main(argv) == 1
    out = capsys.readouterr().out
    assert "Proof: not checked" in out and out.splitlines()[-1].startswith(
        "Council review: failure"
    )
    assert main([*argv, "--require-proof"]) == 2
    said = capsys.readouterr()
    assert "Council review" not in said.out
    assert "the counts say P1 1, and the report has 0 open P1" in said.err
    report.write_text(_based(_text(_block("P1", "open", "F1"), head, P1=1), first), "utf-8")
    assert main([*argv, "--require-proof"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2] == "Proof: 1 block(s), form checked, no command run: open P1 F1."
    assert lines[-1].startswith("Council review: failure: not safe: ")  # the verdict stays last
    assert SECRET not in "\n".join(lines)
    report.write_text(_based(_text(_block("P1", "fixed", "F1"), head), first), "utf-8")
    assert main([*argv, "--require-proof"]) == 0


def test_a_post_with_required_proof_is_refused_before_github_is_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused means nothing is posted: the post path is not entered at all."""
    from devloop import council_status

    entered: list[Path] = []

    def cli(args: object, root: Path) -> int:
        entered.append(root)
        return 0

    monkeypatch.setattr(council_status, "cli", cli)
    root, head = _repo(tmp_path)
    report = tmp_path / "review-pr12.md"
    argv = ["report", "--root", str(root), "--report", str(report), "--post", "--pr", "12"]
    report.write_text(_text("Proof: prose.\n", head, P1=1), encoding="utf-8")
    assert main([*argv, "--require-proof"]) == 2
    assert entered == []
    assert "the counts say P1 1" in capsys.readouterr().err
    assert main(argv) == 0  # not asked for: the post path decides, by the constant
    monkeypatch.setattr(council_report, "PROOF_DEFAULT", "required")
    plain = [a for a in argv if a not in ("--post", "--pr", "12")] + ["--base", "main"]
    assert main(plain) == 2  # with no flag, the command follows the constant
    monkeypatch.setattr(council_report, "PROOF_DEFAULT", "off")
    report.write_text(_text(_block("P1", "open", "F1"), head, P1=1), encoding="utf-8")
    assert main([*argv, "--require-proof"]) == 0
    assert len(entered) == 2


def test_a_lone_return_on_disk_is_refused_and_the_post_reads_the_checked_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Text mode would make the return a line feed; the post path checks what it posts."""
    import argparse

    from devloop import council_status

    root, head = _repo(tmp_path)
    report = tmp_path / "review-pr12.md"
    report.write_bytes(
        _text(_block("P1", "open", "F1"), head, P1=1).replace("\n", "\r", 3).encode()
    )
    argv = ["report", "--root", str(root), "--report", str(report), "--base", "main"]
    assert main([*argv, "--require-proof"]) == 2
    assert "line break that is not a line feed" in capsys.readouterr().err
    report.write_text(_text("Proof: prose.\n", head, P1=1), encoding="utf-8")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    args = argparse.Namespace(pr=12, repo="o/r", report=report, require_proof=True, run_url="")
    assert council_status.cli(args, root) == 2  # refused before an Api exists
    assert "the counts say P1 1" in capsys.readouterr().err
    del args.require_proof  # a caller that never heard of the flag: the default, off
    report.write_text(_based(_text("Proof: prose.\n", head, P1=1), head), encoding="utf-8")
    monkeypatch.setattr(council_status, "Api", lambda *a: (_ for _ in ()).throw(OSError("asked")))
    assert council_status.cli(args, root) == 2 and "asked" in capsys.readouterr().err


def test_the_reader_follows_the_default_when_no_mode_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the default required and no flag, a lone return on disk is still refused."""
    root, head = _repo(tmp_path)
    report = tmp_path / "review-pr12.md"
    report.write_bytes(
        _text(_block("P1", "open", "F1"), head, P1=1).replace("\n", "\r", 3).encode()
    )
    monkeypatch.setattr(council_report, "PROOF_DEFAULT", "required")
    with pytest.raises(council_report.ReportError, match="not a line feed"):
        council_report.read_report(report)
