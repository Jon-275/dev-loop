"""The replay script's comparison, and that its public report never shows private text."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from runner_shell import runner_argv

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("replay", ROOT / "scripts" / "replay.py")
assert _spec is not None and _spec.loader is not None
replay = importlib.util.module_from_spec(_spec)
sys.modules["replay"] = replay
_spec.loader.exec_module(replay)


def _side(prompt: str, *places: tuple[str, int], error: str = "") -> object:
    """Return a side that sent ``prompt``, posted one finding per place, and ended in ``error``."""
    side = replay.Side(prompts=[("high", prompt)], log="Posted.", error=error)
    side.comments = [{"path": p, "line": n, "body": "**P2 — Secret title**\nx"} for p, n in places]
    return side


def test_findings_match_by_severity_file_and_nearby_line() -> None:
    ours = [("P2", "a.py", 10, "x"), ("P1", "b.py", 3, "y")]
    theirs = [("P2", "a.py", 14, "other words"), ("P2", "b.py", 3, "y")]
    assert replay.matched(ours, theirs) == 1
    assert replay.matched(theirs, ours) == 1


def test_identical_prompts_pass_and_different_ones_fail() -> None:
    same, _ = replay.compare("gemini", _side("P"), _side("P"))
    different, lines = replay.compare("gemini", _side("P"), _side("Q"))
    assert same and not different
    assert any(line.startswith("```diff") for line in lines)


def test_a_public_report_holds_no_prompt_path_or_title() -> None:
    src = _side("SECRET PROMPT", ("private/app.py", 3))
    dev = _side(
        "OTHER SECRET", ("private/app.py", 4), error="ReviewError: private/app.py was not reviewed"
    )
    _, lines = replay.compare("gemini", src, dev, public=True)
    text = "\n".join(lines)
    assert "SECRET" not in text and "private/app.py" not in text and "Secret title" not in text
    assert "1 of the source's have a devloop finding" in text
    assert "devloop failed: `ReviewError`" in text
    assert "Posted." not in text  # a side's log line stays out of a public report


def test_a_comment_without_a_heading_or_line_is_not_a_finding() -> None:
    side = replay.Side(
        comments=[
            {"path": "a.py", "line": None, "body": "x"},
            {"path": "a.py"},
            {"line": 3, "body": "x"},
        ]
    )
    assert replay.findings(side) == []


def test_an_unknown_reviewer_is_an_argument_error(tmp_path: Path) -> None:
    import pytest

    with pytest.raises(SystemExit):
        replay.main(
            [
                "--source",
                str(tmp_path),
                "--base",
                "x",
                "--out",
                str(tmp_path),
                "--providers",
                " gpt",
            ]
        )


def _inputs_and_step() -> tuple[dict[str, Any], str]:
    """Return replay.yml's dispatch inputs and its first step's shell text."""
    flow = yaml.safe_load((ROOT / ".github" / "workflows" / "replay.yml").read_text("utf-8"))
    trigger = flow["on"] if "on" in flow else flow[True]
    step = next(s for s in flow["jobs"]["replay"]["steps"] if s.get("id") == "pr")
    return trigger["workflow_dispatch"]["inputs"], str(step["run"])


def test_the_source_repository_is_required_with_no_default() -> None:
    inputs, _ = _inputs_and_step()
    assert inputs["repository"]["required"] is True and "default" not in inputs["repository"]


@pytest.mark.parametrize(
    ("repository", "ok"),
    [
        ("o/r", True),
        ("o/r.x", True),
        ("o/..", False),
        ("o/.", False),
        ("o", False),
        ("../r", False),
    ],
)
def test_the_repository_is_checked_before_any_read(
    tmp_path: Path, repository: str, ok: bool
) -> None:
    _, run = _inputs_and_step()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text('#!/bin/sh\necho "$@" >> "$ASKED"\n', encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    asked, out = tmp_path / "asked", tmp_path / "out"
    asked.write_text("", encoding="utf-8")
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "ASKED": str(asked), "GITHUB_OUTPUT": str(out)}
    env |= {"PR": "7", "REPOSITORY": repository}
    argv = runner_argv("replay.yml", "replay", "pr", run)
    done = subprocess.run(argv, env=env, capture_output=True, check=False)
    assert (done.returncode == 0) is ok and (asked.read_text(encoding="utf-8") != "") is ok
