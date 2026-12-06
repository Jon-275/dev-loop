"""The workflow-step tests run each step in the shell GitHub's runner uses for it.

Invariants.

1. A step with no shell set anywhere runs as ``bash -e``: no ``pipefail``, no ``-u``.
   So a step whose pipe hides a failure exits 0 in the tests, as on the runner, and a
   test that expects the failure fails.
2. The shell is the step's, else the job's default, else the workflow's default.
3. An unknown or custom shell, a missing or repeated step, a ``set -`` line the step
   does not hold, or a working directory the test does not name: the helper refuses.
4. No test outside the helper spells its own shell command line, except the files
   named in EXEMPT, each with its reason and still in use.
"""

from __future__ import annotations

import ast
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from runner_shell import SHELLS, UNSET, WORKFLOWS, runner_argv, shell_of

TESTS = Path(__file__).resolve().parent
#: Where a test may spell a shell command line itself, by (file, function holding it),
#: because it runs no workflow step. ``*`` exempts a whole file, only for a file that
#: never reads the workflows (checked).
EXEMPT = {
    ("runner_shell.py", "<module>"): "the helper's own table",
    ("test_runner_shell.py", "test_the_shell_is_the_steps_then_the_jobs_then_the_workflows"): (
        "spells GitHub's table, to check the helper against it"
    ),
    ("test_runner_shell.py", "test_a_test_that_expects_a_planted_failing_pipe_to_fail_fails"): (
        "runs pytest on the planted test"
    ),
    ("test_runner_shell.py", "test_the_test_may_change_the_text_but_not_add_flags"): (
        "the helper's output, compared"
    ),
    ("test_hook.py", "<module>"): "a command the hook refuses: data, not a command run",
    ("test_hook.py", "test_a_wrapper_or_shell_found_inside_the_project_is_refused"): (
        "names of planted programs the hook must refuse: data, not a command run"
    ),
    ("test_hook_sandbox.py", "_sandboxed"): (
        "runs sh inside the macOS sandbox it tests (sandbox-exec), not a workflow step"
    ),
    ("test_one_sender.py", "<module>"): "its table of shell names: data, not a command run",
    ("test_run_box.py", "*"): "runs sh inside the sandbox it tests, not a workflow step",
    ("test_sync_permissions.py", "test_the_hook_line_refuses_when_devloop_is_not_on_path"): (
        "runs the Claude hook command as Claude Code does (/bin/sh -c)"
    ),
    ("test_sync_permissions.py", "test_the_hook_line_runs_devloop_when_it_is_on_path"): (
        "runs the Claude hook command as Claude Code does (/bin/sh -c)"
    ),
}


def _plant(root: Path, run: str, **keys: dict[str, Any]) -> None:
    """Write ``planted.yml`` in ``root``: one job, one step ``Planted`` running ``run``.

    ``keys`` may hold ``step``, ``job`` and ``flow``: extra keys for each level.
    """
    step = {"name": "Planted", "run": run, **keys.get("step", {})}
    job = {"runs-on": "ubuntu-24.04", "steps": [step], **keys.get("job", {})}
    flow = {"on": "push", "jobs": {"job": job}, **keys.get("flow", {})}
    (root / "planted.yml").write_text(yaml.safe_dump(flow), encoding="utf-8")


def _shell(name: str) -> dict[str, Any]:
    """Return a ``defaults`` block that sets the shell ``name``."""
    return {"defaults": {"run": {"shell": name}}}


def _run_planted(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the planted step with a ``failing`` command on PATH that exits 1."""
    tools = root / "bin"
    tools.mkdir(exist_ok=True)
    (tools / "failing").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (tools / "failing").chmod(0o755)
    env = {"PATH": f"{tools}:/usr/bin:/bin"}
    argv = runner_argv("planted.yml", "job", "Planted", root=root)
    return subprocess.run(argv, env=env, capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({}, ["bash", "-e"]),
        ({"step": {"shell": "bash"}}, ["bash", "--noprofile", "--norc", "-eo", "pipefail"]),
        ({"step": {"shell": "sh"}}, ["sh", "-e"]),
        ({"job": _shell("bash")}, ["bash", "--noprofile", "--norc", "-eo", "pipefail"]),
        ({"flow": _shell("bash")}, ["bash", "--noprofile", "--norc", "-eo", "pipefail"]),
        ({"flow": _shell("bash"), "job": _shell("sh")}, ["sh", "-e"]),
        ({"job": _shell("bash"), "step": {"shell": "sh"}}, ["sh", "-e"]),
    ],
    ids=["unset", "step", "step-sh", "job", "workflow", "job-over-workflow", "step-over-job"],
)
def test_the_shell_is_the_steps_then_the_jobs_then_the_workflows(
    tmp_path: Path, keys: dict[str, Any], expected: list[str]
) -> None:
    _plant(tmp_path, "true\n", **keys)
    assert runner_argv("planted.yml", "job", "Planted", root=tmp_path) == [
        *expected,
        "-c",
        "true\n",
    ]


def test_a_pipe_that_hides_a_failure_passes_in_the_runners_shell(tmp_path: Path) -> None:
    """The runner's ``bash -e`` without pipefail: ``sort`` decides, and the step goes on."""
    _plant(tmp_path, "failing | sort\necho went on\n")
    done = _run_planted(tmp_path)
    assert (done.returncode, done.stdout) == (0, "went on\n")
    _plant(tmp_path, "failing | sort\necho went on\n", step={"shell": "bash"})
    done = _run_planted(tmp_path)
    assert (done.returncode, done.stdout) == (1, "")


def test_an_unset_variable_is_empty_in_the_runners_shell(tmp_path: Path) -> None:
    """No ``-u`` on the runner: a step that names an unset variable reads it as empty."""
    _plant(tmp_path, 'echo "url=${NOT_SET}"\n')
    done = _run_planted(tmp_path)
    assert (done.returncode, done.stdout) == (0, "url=\n")


INNER = """
import subprocess
from pathlib import Path

from runner_shell import runner_argv

ROOT = Path({root!r})


def test_the_planted_step_fails() -> None:
    argv = runner_argv("planted.yml", "job", "Planted", root=ROOT)
    env = {{"PATH": f"{{ROOT / 'bin'}}:/usr/bin:/bin"}}
    assert subprocess.run(argv, env=env, check=False).returncode != 0
"""


@pytest.mark.parametrize(("shell", "code"), [(None, 1), ("bash", 0)], ids=["unset", "bash"])
def test_a_test_that_expects_a_planted_failing_pipe_to_fail_fails(
    tmp_path: Path, shell: str | None, code: int
) -> None:
    """A test of a step written like the harnesses: with no shell set, it must fail.

    It passes only where the step asks for ``pipefail`` itself (``shell: bash``).
    """
    _plant(tmp_path, "failing | sort\n", step={"shell": shell} if shell else {})
    _run_planted(tmp_path)  # writes the failing command
    (tmp_path / "test_planted.py").write_text(INNER.format(root=str(tmp_path)), "utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(TESTS), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTEST_ADDOPTS", None)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist"]
    command += ["-c", str(tmp_path / "pytest.ini"), "--rootdir", str(tmp_path), "test_planted.py"]
    done = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert done.returncode == code, done.stdout + done.stderr
    assert ("1 failed" if code else "1 passed") in done.stdout


@pytest.mark.parametrize(
    ("keys", "said"),
    [
        ({"step": {"shell": "pwsh"}}, "a shell the tests do not know: 'pwsh'"),
        ({"job": _shell("bash -euo pipefail {0}")}, "a custom shell the tests do not know"),
    ],
)
def test_a_shell_the_helper_does_not_know_is_refused(
    tmp_path: Path, keys: dict[str, Any], said: str
) -> None:
    _plant(tmp_path, "true\n", **keys)
    with pytest.raises(ValueError, match=said):
        runner_argv("planted.yml", "job", "Planted", root=tmp_path)


def test_a_missing_or_repeated_step_is_refused(tmp_path: Path) -> None:
    _plant(tmp_path, "true\n")
    with pytest.raises(LookupError, match="0 steps called 'Other'"):
        runner_argv("planted.yml", "job", "Other", root=tmp_path)
    step = {"name": "Planted", "run": "true\n"}
    flow = {"on": "push", "jobs": {"job": {"runs-on": "x", "steps": [step, step]}}}
    (tmp_path / "planted.yml").write_text(yaml.safe_dump(flow), encoding="utf-8")
    with pytest.raises(LookupError, match="2 steps called 'Planted'"):
        runner_argv("planted.yml", "job", "Planted", root=tmp_path)


def test_a_step_is_found_by_its_id_too(tmp_path: Path) -> None:
    _plant(tmp_path, "true\n", step={"id": "it"})
    assert runner_argv("planted.yml", "job", "it", root=tmp_path)[-1] == "true\n"


def test_the_test_may_change_the_text_but_not_add_flags(tmp_path: Path) -> None:
    _plant(tmp_path, "set -e\ntrue\n")
    argv = runner_argv("planted.yml", "job", "Planted", "set -e\nfalse\n", root=tmp_path)
    assert argv == ["bash", "-e", "-c", "set -e\nfalse\n"]
    with pytest.raises(ValueError, match="the test adds 'set -o pipefail'"):
        runner_argv("planted.yml", "job", "Planted", "set -o pipefail\ntrue\n", root=tmp_path)


def test_a_set_line_anywhere_in_the_text_must_be_the_steps(tmp_path: Path) -> None:
    _plant(tmp_path, "true\nset +e\nfalse\nset -e\n")
    script = "echo changed\nset +e\nfalse\nset -e\n"
    assert runner_argv("planted.yml", "job", "Planted", script, root=tmp_path)[-1] == script
    with pytest.raises(ValueError, match="the test adds 'set -o pipefail'"):
        runner_argv("planted.yml", "job", "Planted", "true\n  set -o pipefail\n", root=tmp_path)


@pytest.mark.parametrize(
    "keys",
    [
        {"job": {"defaults": {"run": {"working-directory": "pr"}}}},
        {"flow": {"defaults": {"run": {"working-directory": "pr"}}}},
        {
            "flow": {"defaults": {"run": {"working-directory": "other"}}},
            "step": {"working-directory": "pr"},
        },
    ],
    ids=["job", "workflow", "step-over-workflow"],
)
def test_a_default_working_directory_counts_as_the_steps(
    tmp_path: Path, keys: dict[str, Any]
) -> None:
    _plant(tmp_path, "true\n", **keys)
    with pytest.raises(ValueError, match="runs in 'pr', the test says None"):
        runner_argv("planted.yml", "job", "Planted", root=tmp_path)
    assert runner_argv("planted.yml", "job", "Planted", working_directory="pr", root=tmp_path)


def test_a_working_directory_must_be_named_by_the_test(tmp_path: Path) -> None:
    _plant(tmp_path, "true\n", step={"working-directory": "pr"})
    with pytest.raises(ValueError, match="runs in 'pr', the test says None"):
        runner_argv("planted.yml", "job", "Planted", root=tmp_path)
    assert runner_argv("planted.yml", "job", "Planted", working_directory="pr", root=tmp_path)
    _plant(tmp_path, "true\n")
    with pytest.raises(ValueError, match="runs in None, the test says 'pr'"):
        runner_argv("planted.yml", "job", "Planted", working_directory="pr", root=tmp_path)


def test_no_shared_workflow_sets_a_shell_today() -> None:
    """A fact about today, so a step that sets one is a choice made here, with its tests."""
    chosen = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        flow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, job in flow["jobs"].items():
            for step in job.get("steps", []):
                if "run" in step and shell_of(flow, job, step) != UNSET:
                    chosen.append((path.name, name, step.get("name")))
    assert chosen == [] and set(SHELLS) == {"bash", "sh"}


def _is_shell(word: object) -> bool:
    """Return whether ``word`` names bash or sh, by any path."""
    return isinstance(word, str) and Path(word).name in {"bash", "sh"}


#: Calls that always run a shell, by their last name: ``os.system`` and ``os.popen`` only
#: from ``os`` or imported bare, the rest from any module or imported bare.
ALWAYS_A_SHELL = {"getoutput", "getstatusoutput", "create_subprocess_shell"}
OS_SHELLS = {"system", "popen"}
#: Calls whose positional arguments are the command line; ``os.spawn*`` take a mode first.
EXEC_CALLS = {"create_subprocess_exec", "posix_spawn", "posix_spawnp"} | {
    f"exec{kind}" for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")
}
SPAWN_CALLS = {f"spawn{kind}" for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}


#: Programs that run the command after their own flags and values.
WRAPPERS = frozenset(
    "env timeout sandbox-exec nice nohup sudo doas stdbuf setsid time xargs caffeinate"
    " flock chroot unshare ionice taskset".split()
)


def _words_name_a_shell(words: list[str | None]) -> bool:
    """Return whether ``words``, a command line, runs bash or sh.

    The shell is the first word; or any word after a first word in WRAPPERS (``env``
    with any flags or assignments, ``timeout 5``, ``sandbox-exec -p ...``); or any word
    followed by a flag or by a value the source does not spell (``uv run bash -c``).
    ``None`` stands for a word that is not a literal.
    """
    if not words:
        return False
    if _is_shell(words[0]):
        return True
    if words[0] is not None and Path(words[0]).name in WRAPPERS:
        return any(_is_shell(word) for word in _split_env_strings(words[1:]))
    return any(
        _is_shell(word) and (after is None or after.startswith("-"))
        for word, after in zip(words, words[1:], strict=False)
    )


#: Stands for the words of a text shlex cannot split: the guard fails closed on it.
UNSPLITTABLE = "sh"


def _shell_words(text: str) -> list[str]:
    """Return ``text`` split as a shell splits it (quotes removed), else [UNSPLITTABLE]."""
    try:
        return shlex.split(text)
    except ValueError:
        return [UNSPLITTABLE]


def _split_env_strings(words: list[str | None]) -> list[str | None]:
    """Return ``words`` with the string ``env -S`` (``--split-string``) splits, split."""
    out: list[str | None] = []
    for before, word in zip([None, *words], words, strict=False):
        if word is not None and before in {"-S", "--split-string"}:
            out += _shell_words(word)
        elif word is not None and word.startswith(("-S", "--split-string=")):
            out += _shell_words(word.removeprefix("--split-string=").removeprefix("-S"))
        else:
            out.append(word)
    return out


#: Stands for an f-string's hole: a word holding one is not a literal.
HOLE = "\0"


def _static_text(node: ast.expr) -> str | None:
    """Return a string literal's text, an f-string's or a ``+`` sum's, or None.

    Each f-string hole and each operand of a sum that is not a literal is HOLE.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts = [_static_text(node.left), _static_text(node.right)]
        return None if parts == [None, None] else "".join(HOLE if t is None else t for t in parts)
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else HOLE for v in node.values)
    return None


def _word(node: ast.expr) -> str | None:
    """Return ``node`` as one literal word of a command line, or None if it is not one."""
    text = _static_text(node)
    return None if text is None or HOLE in text else text


def _split_words(call: ast.Call) -> list[str | None]:
    """Return the words ``call`` splits a literal text into, else [].

    The call is ``shlex.split(...)`` or ``split(...)`` imported bare, split as a shell
    splits (``_shell_words``), or ``"...".split()``, split at white space. A word with
    an f-string hole is None. [] when it is no such split or its text is not written in
    the call.
    """
    func = call.func
    if isinstance(func, ast.Name) and func.id == "split" and call.args:
        text, as_shell = _static_text(call.args[0]), True
    elif not (isinstance(func, ast.Attribute) and func.attr == "split"):
        return []
    elif isinstance(func.value, ast.Name) and func.value.id == "shlex" and call.args:
        text, as_shell = _static_text(call.args[0]), True
    else:
        text, as_shell = _static_text(func.value), False
    if text is None:
        return []
    words = _shell_words(text) if as_shell else text.split()
    return [None if HOLE in word else word for word in words]


def _spells_a_shell(node: ast.AST) -> bool:
    """Return whether ``node`` runs a shell command line the helper did not give.

    Caught: a list or tuple that runs bash or sh by any path (``_words_name_a_shell``:
    first, after a wrapper such as ``env -i``, ``env -S "bash -e"``, ``timeout 5`` or
    ``sandbox-exec -p ...``, or before a flag), its words literals, f-strings or ``+``
    sums; the same words as the positional arguments of ``create_subprocess_exec``,
    ``os.exec*``, ``os.posix_spawn*`` or ``os.spawn*`` (after the mode); the same words
    in a literal split into a command (``shlex.split("'bash' -c ...")``, ``split(...)``
    imported bare, ``("bash -c " + step).split()``), where ``shlex.split`` and
    ``env -S`` texts are split as a shell splits them and one shlex cannot split counts
    as a shell; any call with ``shell=True``; and
    ``os.system``, ``os.popen``, ``getoutput``,
    ``getstatusoutput`` and ``create_subprocess_shell``, by module or imported bare,
    which always run a shell.
    """
    if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        return _words_name_a_shell([_word(e) for e in node.elts])
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else ""
        bare = func.id if isinstance(func, ast.Name) else ""
        if name in ALWAYS_A_SHELL or bare in ALWAYS_A_SHELL | OS_SHELLS:
            return True
        if name in OS_SHELLS and isinstance(func, ast.Attribute):
            if isinstance(func.value, ast.Name) and func.value.id == "os":
                return True
        if name in EXEC_CALLS | SPAWN_CALLS or bare in EXEC_CALLS | SPAWN_CALLS:
            args = node.args[1:] if (name or bare) in SPAWN_CALLS else node.args
            if _words_name_a_shell([_word(a) for a in args]):
                return True
        if _words_name_a_shell(_split_words(node)):
            return True
        return any(
            k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True
            for k in node.keywords
        )
    return False


def _own_shells(path: Path) -> dict[str, int]:
    """Count, by the function that holds them, the shell command lines ``path`` spells.

    Code outside any function counts under ``<module>``. Not seen: a shell named
    through a variable or built at run time (``[shell, "-c", x]``, ``"".join(...)``,
    ``shlex.split(text)`` of a text held elsewhere, ``*argv`` passed to an exec call);
    a shell after a program not in WRAPPERS and before a literal word that is not a flag
    (``["uv", "run", "bash", "x.sh"]``); a module or helper imported under another
    name (``import os as o``, ``from subprocess import getoutput as g``); ``shell=``
    set from a variable; and a helper of another module that runs one.
    """
    found: dict[str, int] = {}

    def visit(node: ast.AST, holder: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            holder = node.name
        if _spells_a_shell(node):
            found[holder] = found.get(holder, 0) + 1
        for child in ast.iter_child_nodes(node):
            visit(child, holder)

    visit(ast.parse(path.read_text(encoding="utf-8")), "<module>")
    return found


def _whole_files_that_name_the_workflows(
    exempt: dict[tuple[str, str], str], root: Path
) -> list[str]:
    """Return the files exempt whole (``*``) under ``root`` that mention ``.github``.

    A whole-file exemption is only for a file that never reads the workflows, so this
    must be empty: otherwise a harness in that file would be hidden.
    """
    whole = sorted(name for name, holder in exempt if holder == "*")
    return [name for name in whole if ".github" in (root / name).read_text(encoding="utf-8")]


def test_no_test_spells_its_own_shell_for_a_workflow_step() -> None:
    """Every harness takes its command line from runner_argv; the exemptions are named.

    An exemption names a file and the one function in it that may spell a shell, so a
    new harness in an exempt file is still caught; an exemption no longer used fails.
    """
    found = {
        (str(path.relative_to(TESTS)), holder): count
        for path in sorted(TESTS.rglob("*.py"))
        for holder, count in _own_shells(path).items()
    }
    whole = {name for name, holder in EXEMPT if holder == "*"}
    assert _whole_files_that_name_the_workflows(EXEMPT, TESTS) == []
    left = {key: n for key, n in found.items() if key not in EXEMPT and key[0] not in whole}
    assert left == {}
    used = {key for key in found if key in EXEMPT} | {(f, "*") for f, _ in found if f in whole}
    assert used == set(EXEMPT), f"exemptions no longer used: {set(EXEMPT) - used}"
    print(f"{len(EXEMPT)} exempt: " + ", ".join(f"{f}:{h}" for f, h in sorted(EXEMPT)))


GUARDED = """
import asyncio, os, platform, shlex, shutil, subprocess
from os import system
from shlex import split
from subprocess import getoutput

def harness(step, shell):
    subprocess.run(["bash", step])
    subprocess.run(("/opt/homebrew/bin/bash", "-c", step))
    subprocess.run(["/usr/bin/env", "bash", "-c", step])
    subprocess.run(["sh", "-c", step])
    subprocess.run(step, shell=True)
    os.system(step)
    subprocess.getoutput(step)
    getoutput(step)
    system(step)
    subprocess.run(["env", "-i", "PATH=/bin", "bash", "-c", step])
    subprocess.run(["timeout", "5", "bash", "-c", step])
    subprocess.run(["sandbox-exec", "-p", "(version 1)", "sh", "-c", step])
    subprocess.run(["uv", "run", "bash", "-c", step])
    subprocess.run(["env", "FOO=1", "bash", "x.sh"])  # only the wrapper rule sees these two
    subprocess.run(("timeout", "5", "sh", "x.sh"))
    subprocess.run(shlex.split(f"bash -eo pipefail -c {step}"))
    subprocess.run(shlex.split(f"uv run bash {step}"))
    subprocess.run(split("sh -c true"))
    subprocess.run("/bin/bash -c true".split())
    subprocess.run(("bash -c " + step).split())
    subprocess.run(["/usr/bin/env", "-S", "bash -e", "x.sh"])
    subprocess.run(["env", "--split-string=sh -e", "x.sh"])
    subprocess.run([f"/bin/{'bash'}x", "x.sh"], cwd="a")  # a hole, then a literal: not seen
    subprocess.run([f"bash", "x.sh"])
    subprocess.run(["uv", "run", "bash", f"{step}.sh"])  # a word with a hole is no literal
    subprocess.run(["ba" + "sh", "x.sh"])
    subprocess.run(["bash" + "", "-c", step])
    subprocess.run(shlex.split("'bash' -c true"))
    subprocess.run(split('"/bin/sh" x.sh'))
    subprocess.run(["env", "-S", "'bash' -e", "x.sh"])
    subprocess.run(shlex.split("echo 'unclosed"))  # shlex cannot split it: counted
    asyncio.create_subprocess_exec("bash", "-c", step)
    os.execvp("bash", ["x", "-c", step])
    os.spawnl(os.P_WAIT, "/bin/sh", "sh", "x.sh")
    pool.system(step, shell=True)
    subprocess.run([shell, "-c", step])  # a shell held in a variable: not seen
    subprocess.run(["python", "-c", step])  # not a shell
    subprocess.run(["uv", "tool", "run", "bash", "x.sh"])  # uv is no wrapper here: not seen
    shutil.which("bash"), [shutil.which(n) for n in ("uv", "bash", "sha256sum")]  # names
    platform.system(), "see the bash docs".split(), shlex.split(step)  # not seen

PLAIN = ["bash", "-e"]
"""


def test_the_guard_sees_each_form_of_a_shell_and_names_where(tmp_path: Path) -> None:
    (tmp_path / "harness.py").write_text(GUARDED, encoding="utf-8")
    assert _own_shells(tmp_path / "harness.py") == {"harness": 34, "<module>": 1}


def test_a_whole_file_exemption_of_a_file_naming_the_workflows_is_found(tmp_path: Path) -> None:
    (tmp_path / "reads.py").write_text('FLOWS = ".github/workflows"\n', encoding="utf-8")
    (tmp_path / "plain.py").write_text("X = 1\n", encoding="utf-8")
    exempt = {("reads.py", "*"): "planted", ("plain.py", "*"): "planted"}
    exempt |= {("reads2.py", "f"): "one function only: not checked"}
    assert _whole_files_that_name_the_workflows(exempt, tmp_path) == ["reads.py"]
