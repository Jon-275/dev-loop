"""``devloop init --callers``: the caller workflows it writes, and the files it never touches."""

import os
import random
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

import devloop.init as init_module
from devloop import __version__, council, sync
from devloop.cli import main
from devloop.init import (
    CALLERS,
    InitError,
    Request,
    caller_path,
    init,
    init_callers,
    render,
    reviewers,
)
from devloop.pins import refs as pin_refs
from devloop.sync import SyncError

REPO = Path(__file__).resolve().parents[1]
SHARED = REPO / ".github" / "workflows"
OLD, NEW = "a" * 40, "b" * 40
TAG = f"v{__version__}"  # the installed release, which a tag --ref must name
GEMINI = (("gemini", "GEMINI_API_KEY"),)
EVERY = Request(tuple(CALLERS), NEW, "main", GEMINI)
#: dev-loop's own caller of each shared workflow, which its own tests pin and CI runs.
#: None calls ``pr-size.yml``: dev-loop measures itself on pull_request_target (decision 0032).
OWN = {
    "drift": "repository-drift.yml",
    "council": "council-trusted.yml",
    "base": "base-trusted.yml",
    "metrics": "metrics-weekly.yml",
    "settings": "settings-weekly.yml",
    "reviews": "review-trusted.yml",
    "review-replies": "labels-replies.yml",
}


def _repo(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    return root


def _tree(root: Path) -> dict[str, object]:
    """Everything under ``root`` but ``.git``: a file's bytes, a link's target, a folder."""
    found: dict[str, object] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel.split("/")[0] != ".git":
            found[rel] = (
                ("link", os.readlink(path))
                if path.is_symlink()
                else path.read_bytes()
                if path.is_file()
                else "folder"
            )
    return found


def _loaded(text: bytes | str) -> dict[str, Any]:
    data: dict[Any, Any] = yaml.safe_load(text)
    if True in data:  # YAML 1.1 reads an unquoted key `on` as True
        data["on"] = data.pop(True)
    return data


def _written(root: Path, request: Request = EVERY) -> Path:
    """Write the request's callers into a new project at ``root``."""
    init_callers(_repo(root), request)
    return root


def test_no_rendering_is_a_caller_doctor_warns_about(tmp_path: Path) -> None:
    root = _written(tmp_path)
    assert council.caller_warnings(root) == council.base_caller_warnings(root) == []
    # The rules judged something: each call is found, and a rendering without an event warns.
    for name in ("council", "base"):
        (found,) = council._callers(root, f"{name}.yml")
        assert found[0] == caller_path(name)
        path = root / caller_path(name)
        path.write_text(path.read_text("utf-8").replace(", edited", ""), "utf-8")
    assert len(council.caller_warnings(root)) == len(council.base_caller_warnings(root)) == 1


@pytest.mark.parametrize("name", CALLERS)
def test_a_rendering_grants_and_passes_exactly_what_the_shared_workflow_asks(name: str) -> None:
    text = render(name, NEW, "main", GEMINI).decode()
    assert pin_refs(text) == {NEW} and "__" not in text  # one ref
    flow = _loaded(text)
    assert flow["permissions"] == {"contents": "read"}
    called = [job["uses"].split("/")[-1] for job in flow["jobs"].values()]
    assert called == [f"{shared}@{NEW}" for shared in CALLERS[name]]
    for job in flow["jobs"].values():
        assert set(job) <= {"uses", "permissions", "with", "secrets", "needs", "if"}  # no steps
        shared = _loaded((SHARED / job["uses"].split("/")[-1].split("@")[0]).read_text("utf-8"))
        assert job["uses"].startswith("Jon-275/dev-loop/.github/workflows/")
        inputs = shared["on"]["workflow_call"].get("inputs", {})
        passed = job.get("with", {})
        assert {key for key, value in inputs.items() if value["required"]} == set(passed)
        if "devloop" in inputs:
            assert passed["devloop"] == f"git+https://github.com/Jon-275/dev-loop@{NEW}"
        # A key goes only to the review, by name: never the whole set, never the token.
        keyed = {"api_key": "${{ secrets.GEMINI_API_KEY }}"} if "provider" in passed else {}
        assert job.get("secrets", {}) == keyed
        asked = {"contents": "read"}  # GitHub starts no call into another repository without it
        asked |= shared["permissions"]
        for one in shared["jobs"].values():
            asked |= one.get("permissions", {})
        assert job["permissions"] == asked


#: The places dev-loop's own callers differ from what ``devloop init`` writes. dev-loop's
#: gate may read workflow runs, so its callers call gate-bound.yml, gate.yml with
#: ``actions: read``; adopters keep gate.yml with no actions scope. dev-loop's weekly
#: settings check passes its own read token; an adopter's has none until they make one
#: (docs/github-settings.md). So the rendering is compared with dev-loop's caller mapped
#: back: the copy's name to gate.yml, that one scope dropped, and the token line dropped.
OWN_GATE_TO_ADOPTERS = (
    ("uses: ./.github/workflows/gate-bound.yml\n", "uses: ./.github/workflows/gate.yml\n"),
    (
        "    permissions:\n      actions: read\n      checks: read\n",
        "    permissions:\n      checks: read\n",
    ),
    ("    secrets:\n      token: ${{ secrets.SETTINGS_READ_TOKEN }}\n", ""),
)


def _as_adopters(own: str) -> str:
    """Return dev-loop's own caller as an adopter's: on gate.yml, no actions scope, no token."""
    for before, after in OWN_GATE_TO_ADOPTERS:
        own = own.replace(before, after)
    return own


@pytest.mark.parametrize("name", OWN)
def test_a_rendering_is_dev_loops_own_caller_with_the_call_pinned(name: str) -> None:
    own = _as_adopters((SHARED / OWN[name]).read_text("utf-8"))
    own = own.replace("uses: ./.github", "uses: Jon-275/dev-loop/.github").replace(
        ".yml\n", f".yml@{NEW}\n"
    )
    own = re.sub(
        r"devloop: ['\"]?\.['\"]?\n",
        f"devloop: git+https://github.com/Jon-275/dev-loop@{NEW}\n",
        own,
    )
    expected, got = _loaded(own), _loaded(render(name, NEW, "main", GEMINI))
    if "concurrency" in expected:  # a group of its own name, so it meets no group of the project's
        group = expected["concurrency"]["group"].replace("repository-pr-", "devloop-")
        expected["concurrency"]["group"] = group.replace("repository-", "devloop-")
    expected["jobs"]["drift" if name == "drift" else next(iter(expected["jobs"]))].setdefault(
        "permissions", {"contents": "read"}
    )
    del expected["name"], got["name"]
    if name == "base":
        # dev-loop turns gate.base_check on (decision 0033): its caller names the pull
        # request for the gate and wakes it last. An adopter's, with the setting off by
        # default, does neither; docs/gate.md says what to add to turn it on.
        del expected["run-name"], expected["jobs"]["gate"]
    assert got == expected


def test_the_validation_caller_whole() -> None:
    assert _loaded(render("validation", NEW, "trunk")) == {
        "name": "devloop validation",
        "on": {
            "pull_request": {"types": ["opened", "synchronize", "reopened"]},
            "push": {"branches": ["trunk"]},
        },
        "permissions": {"contents": "read"},
        "concurrency": {
            "group": "devloop-validation-"
            "${{ github.event_name == 'push' && github.sha || github.ref }}",
            "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
        },
        "jobs": {
            "hygiene": {
                "uses": f"Jon-275/dev-loop/.github/workflows/pr-validation.yml@{NEW}",
                "permissions": {"contents": "read"},
                "with": {"devloop": f"git+https://github.com/Jon-275/dev-loop@{NEW}"},
            }
        },
    }


@pytest.mark.parametrize("name", ["drift", "validation"])
@pytest.mark.parametrize("branch", ["true", "1.0", "null", "no", "0x1F", "release/1.0", "b" * 100])
def test_a_branch_name_reaches_the_workflow_as_the_same_text(name: str, branch: str) -> None:
    flow = _loaded(render(name, NEW, branch))
    assert flow["on"]["push"] == {"branches": [branch]}
    assert flow["on"]["pull_request"].get("branches", [branch]) == [branch]


@pytest.mark.parametrize(
    ("ref", "branch"),
    [(NEW, bad) for bad in ("a]", "-x", "a#b", "b" * 101, "${{x}}", "main\n", 'a"', "", None)]
    + [
        (bad, "main")
        for bad in (
            "v١.٢.٣",
            "v0.13.0\n",
            "v01.2.3",
            "v0.013.0",
            "a" * 39,
            "a" * 41,
            "A" * 40,
            "main",
            "",
        )
    ],
)
def test_a_value_that_is_not_a_ref_or_a_branch_is_refused(ref: str, branch: str | None) -> None:
    with pytest.raises(InitError):
        render("drift", ref, branch)


@pytest.mark.parametrize("seed", range(25))
def test_after_any_runs_and_edits_each_file_is_devloops_rendering_or_the_projects(
    tmp_path: Path, seed: int
) -> None:
    """The end state: init wrote what it was asked, and never a file that was not its own."""
    rng = random.Random(seed)
    init(_repo(tmp_path / "bare"))
    root = _repo(tmp_path / "project")
    model: dict[str, tuple[bool, bytes]] = {}  # path -> (init may replace it, its bytes)
    for _ in range(8):
        path = caller_path(rng.choice(list(CALLERS)))
        match rng.choice(["init", "init", "edit", "foreign", "delete", "crlf"]):
            case "init":
                names = tuple(rng.sample(list(CALLERS), rng.randint(1, len(CALLERS))))
                needs = {"validation", "drift"} & set(names)
                keys = GEMINI if "reviews" in names else ()
                request = Request(names, rng.choice([OLD, NEW]), "main" if needs else None, keys)
                chosen = {
                    caller_path(name): render(name, request.ref or "", "main", keys)
                    for name in names
                }
                before = _tree(root)
                if any(not model[rel][0] for rel in chosen if rel in model):
                    with pytest.raises(InitError):
                        init_callers(root, request)
                    assert _tree(root) == before, f"seed {seed}: a refused run wrote something"
                    continue
                init_callers(root, request)
                for rel, data in chosen.items():
                    same = rel in model and model[rel][1].replace(b"\r\n", b"\n") == data
                    model[rel] = (True, model[rel][1] if same else data)
                assert init_callers(root, request).changes == [], f"seed {seed}: not idempotent"
            case "edit" if path in model:
                model[path] = (False, model[path][1] + b"# ours now\n")
            case "foreign":
                model[path] = (False, b"name: the project's own\n")
            case "delete":
                model.pop(path, None)
                (root / path).unlink(missing_ok=True)
            case "crlf" if path in model:
                model[path] = (model[path][0], model[path][1].replace(b"\n", b"\r\n"))
        if path in model:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(model[path][1])
        if (root / "devloop.toml").exists():  # nothing else in the project is init's concern
            expected = _tree(tmp_path / "bare") | {rel: data for rel, (_, data) in model.items()}
            if (root / ".github/workflows").exists():
                expected[".github/workflows"] = "folder"
            assert _tree(root) == expected, f"seed {seed}"


@pytest.mark.parametrize("half", [False, True])
def test_a_run_stopped_at_any_step_is_finished_by_the_same_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, half: bool
) -> None:
    def start(root: Path) -> Path:
        """Two callers at the old ref and no devloop.toml: a create and updates are due."""
        _written(root, Request(("council", "base"), OLD))
        (root / "devloop.toml").unlink()
        return root

    request = Request(("council", "base", "size"), NEW)
    init_callers(start(tmp_path / "reference"), request)
    expected = _tree(tmp_path / "reference")
    assert ".devloop/tmp" not in expected
    replace_file, write_file, write_text = os.replace, Path.write_bytes, Path.write_text
    step = 0
    while True:
        root, done = start(tmp_path / f"run{step}"), 0

        def fail_at_step(real: Callable[..., object], path: Path, data: bytes | str) -> object:
            nonlocal done
            done += 1
            if done == step + 1:  # noqa: B023 - the loop variable is read within this pass
                if half and real is not replace_file:
                    real(path, data[: len(data) // 2])
                raise OSError("interrupted")
            return real(path, data)

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", partial(fail_at_step, replace_file))
            for name, real in (("write_bytes", write_file), ("write_text", write_text)):
                method = partial(fail_at_step, real)
                patch.setattr(Path, name, lambda self, data, _m=method: _m(self, data))
            try:
                init_callers(root, request)
            except OSError:
                init_callers(root, request)
                assert _tree(root) == expected, f"stopped at step {step + 1}"
                assert init_callers(root, request).changes == []
                step += 1
                continue
        break
    assert step >= 8  # devloop.toml and three callers, each a write and a rename


def _foreign(root: Path) -> None:
    (root / ".github/workflows").mkdir(parents=True)
    (root / caller_path("size")).write_text("name: ours\n", "utf-8")


def _changed(root: Path) -> None:
    _foreign(root)
    (root / caller_path("size")).write_bytes(render("size", OLD) + b"# ours now\n")


def _resealed_by_hand(root: Path) -> None:
    _foreign(root)
    text = render("size", OLD).decode().replace(f"ref={OLD}", f"ref={NEW}")
    (root / caller_path("size")).write_text(text, "utf-8")


def _latin1(root: Path) -> None:
    _foreign(root)
    (root / caller_path("size")).write_bytes("name: café\n".encode("latin-1"))


def _seal_with_a_note(root: Path) -> None:
    _foreign(root)
    first, _, body = render("size", OLD).partition(b"\n")
    (root / caller_path("size")).write_bytes(first + b" # our note\n" + body)


def _workflow_link(root: Path) -> None:
    (root / ".github/workflows").mkdir(parents=True)
    (root.parent / "outside" / "ci.yml").write_text("name: elsewhere\n", "utf-8")
    (root / ".github/workflows/ci.yml").symlink_to(root.parent / "outside" / "ci.yml")


def _file_link(root: Path) -> None:
    (root / ".github/workflows").mkdir(parents=True)
    (root / caller_path("size")).symlink_to(root.parent / "outside" / "file.yml")


def _folder_at_file(root: Path) -> None:
    (root / caller_path("size")).mkdir(parents=True)


def _workflows_link(root: Path) -> None:
    (root / ".github").mkdir()
    (root / ".github/workflows").symlink_to(root.parent / "outside", target_is_directory=True)


def _github_link(root: Path) -> None:
    (root / ".github").symlink_to(root.parent / "outside", target_is_directory=True)


def _another_caller(root: Path) -> None:
    (root / ".github/workflows").mkdir(parents=True)
    text = "jobs:\n  size:\n    uses: Jon-275/dev-loop/.github/workflows/pr-size.yml@v0.13.0\n"
    (root / ".github/workflows/ci.yml").write_text(text, "utf-8")


def _hygiene_caller(root: Path) -> None:
    """Add a caller of the combined workflow, as projects that adopted devloop early have."""
    (root / ".github/workflows").mkdir(parents=True)
    text = (
        "jobs:\n  hygiene:\n    uses: Jon-275/dev-loop/.github/workflows/pr-hygiene.yml@v0.13.0\n"
    )
    (root / ".github/workflows/pr.yml").write_text(text, "utf-8")


def _not_a_repository(root: Path) -> None:
    (root / ".git").rmdir()


def _a_gate_caller(root: Path) -> None:
    (root / ".github/workflows").mkdir(parents=True)
    text = "jobs:\n  gate:\n    uses: Jon-275/dev-loop/.github/workflows/gate.yml@v0.13.0\n"
    (root / ".github/workflows/on-checks.yml").write_text(text, "utf-8")


def _our_reviews(root: Path) -> None:
    _a_gate_caller(root)
    text = "jobs:\n  gemini:\n    uses: Jon-275/dev-loop/.github/workflows/review.yml@v0.13.0\n"
    (root / ".github/workflows/model-reviews.yml").write_text(text, "utf-8")


def test_the_reviews_caller_has_a_job_for_each_reviewer_and_waits_for_them_all(
    tmp_path: Path,
) -> None:
    keys = reviewers("gemini,my-model,reflection=REFLECTION_KEY")
    assert keys == (
        ("gemini", "GEMINI_API_KEY"),
        ("my-model", "MY_MODEL_API_KEY"),
        ("reflection", "REFLECTION_KEY"),
    )
    text = render("reviews", NEW, None, keys).decode()
    seal = init_module._SEAL.fullmatch(text.split("\n", 1)[0])  # the seal records them
    assert seal is not None and seal["ref"] == NEW
    assert seal["reviewers"] == (
        "gemini:GEMINI_API_KEY,my-model:MY_MODEL_API_KEY,reflection:REFLECTION_KEY"
    )
    jobs = _loaded(text)["jobs"]
    assert list(jobs) == ["unapprove", "gemini", "my-model", "reflection", "labels", "merge-gate"]
    assert text.count("\n  gemini:\n") == 1  # a job written twice is one job to a YAML reader
    assert jobs["labels"]["needs"] == ["gemini", "my-model", "reflection"]
    assert jobs["labels"]["if"] == jobs["merge-gate"]["if"] == "always()"
    for provider, secret in keys:
        assert jobs[provider]["with"]["provider"] == provider
        assert jobs[provider]["secrets"] == {"api_key": f"${{{{ secrets.{secret} }}}}"}
    # Another workflow may call the labels check and the gate as well; that is by design.
    _a_gate_caller(_repo(tmp_path))
    init_callers(tmp_path, Request(("reviews", "review-replies"), NEW, None, keys))
    assert (tmp_path / caller_path("reviews")).read_bytes() == text.encode()


@pytest.mark.parametrize(
    "spec",
    ["labels", "unapprove", "merge-gate", "true", "on", "gemini,gemini", "Gemini", "", "a,",
     "x=GITHUB_TOKEN", "x=lower", "x=A=B", "x=A B", "x y", "x=A\n", "-x", "a" * 91,
     "x=" + "A" * 101],
)  # fmt: skip
def test_a_reviewer_that_cannot_be_a_job_or_a_key_is_refused(spec: str) -> None:
    with pytest.raises(InitError):
        reviewers(spec)
    provider, _, secret = spec.partition("=")
    with pytest.raises(InitError):  # and render takes no reviewer that --reviewers would not
        render("reviews", NEW, None, ((provider, secret or "A_KEY"), ("gemini", "A_KEY")))


def test_the_longest_names_are_taken_with_their_default_secret() -> None:
    assert reviewers("a" * 90 + ",b=" + "B" * 100) == (
        ("a" * 90, "A" * 90 + "_API_KEY"),
        ("b", "B" * 100),
    )


def test_render_takes_each_reviewer_once() -> None:
    with pytest.raises(InitError, match="--reviewers would accept"):
        render("reviews", NEW, None, (("gemini", "A_KEY"), ("gemini", "B_KEY")))


def test_a_name_that_holds_a_template_marker_is_put_in_as_it_is() -> None:
    """A secret or branch name may hold ``__REF__``: it is never read as a marker."""
    text = render("reviews", NEW, None, (("gemini", "TEAM__KEY__"), ("other", "TEAM__REF__")))
    assert "secrets.TEAM__KEY__" in text.decode() and "secrets.TEAM__REF__" in text.decode()
    assert "a__REF__" in render("drift", NEW, "a__REF__").decode()


def test_a_template_value_left_unfilled_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "templates" / "callers").mkdir(parents=True)
    text = "jobs:\n  size:\n    uses: x/size.yml@__REF__\n    with:\n      a: __TYPO__\n"
    (tmp_path / "templates" / "callers" / "size.yml").write_text(text, "utf-8")
    monkeypatch.setattr(init_module, "resources", SimpleNamespace(files=lambda _: tmp_path))
    with pytest.raises(InitError, match="nothing filled in"):
        render("size", NEW)


REFUSED: list[tuple[Callable[[Path], None] | None, Request, str]] = [
    (_our_reviews, Request(("reviews",), NEW, None, GEMINI), "model-reviews.yml (already calls"),
    (None, Request(("reviews",), NEW), "name them with --reviewers"),
    (None, Request(("reviews",), TAG, None, GEMINI), "pin it to a commit"),
    (None, Request(("size",), NEW, None, GEMINI), "used only by the reviews caller"),
    (_foreign, Request(("council", "size"), NEW), "devloop-size.yml (not written by devloop)"),
    (_changed, Request(("council", "size"), NEW), "(changed since devloop wrote it)"),
    (_resealed_by_hand, Request(("size",), NEW), "(changed since devloop wrote it)"),
    (_latin1, Request(("size",), NEW), "devloop-size.yml (not written by devloop)"),
    (_seal_with_a_note, Request(("size",), NEW), "devloop-size.yml (not written by devloop)"),
    (_workflow_link, Request(("size",), NEW), "ci.yml (a link, which init does not read)"),
    (_file_link, Request(("council", "size"), NEW), "(a link or not a regular file)"),
    (_folder_at_file, Request(("size",), NEW), "(a link or not a regular file)"),
    (_workflows_link, Request(("size",), NEW), ".github/workflows is a link"),
    (_github_link, Request(("size",), NEW), ".github is a link"),
    (_another_caller, Request(("council", "size"), NEW), "ci.yml (already calls pr-size.yml"),
    (_hygiene_caller, Request(("size",), NEW), "pr.yml (already calls pr-hygiene.yml"),
    (_hygiene_caller, Request(("validation",), NEW, "main"), "pr.yml (already calls pr-hygiene"),
    (_not_a_repository, Request(("size",), NEW), "not the top of a git repository"),
    (None, Request(("size", "nothing"), NEW), "unknown caller 'nothing'"),
    (None, Request(("size", "size"), NEW), "each caller once"),
    (None, Request((), NEW), "each caller once"),
    (None, Request(("size", "drift"), NEW), "pass its name with --default-branch"),
    (None, Request(("size",), NEW, "main"), "used by none of these callers"),
    (None, Request(("size",), "v0.12.9"), "not a release of the installed devloop"),
    (None, Request(("size",)), "pass --ref <commit>"),
]


@pytest.mark.parametrize(("arrange", "request_", "why"), REFUSED, ids=[r[2] for r in REFUSED])
def test_a_refused_run_writes_nothing_at_all(
    tmp_path: Path, arrange: Callable[[Path], None] | None, request_: Request, why: str
) -> None:
    root = _repo(tmp_path / "project")
    (tmp_path / "outside").mkdir()
    if arrange is not None:
        arrange(root)
    before = _tree(tmp_path)
    with pytest.raises(InitError) as refused:
        init_callers(root, request_)
    assert why in str(refused.value)
    assert _tree(tmp_path) == before  # no devloop.toml, no AGENTS.md, no other caller


NAMESAKES = (
    "jobs:\n  a:\n    uses: ./.github/workflows/base.yml\n"
    "  b:\n    uses: someone/dev-loop/.github/workflows/council.yml@v1\n"
    "  # c:\n  #   uses: Jon-275/dev-loop/.github/workflows/base.yml@v1\n"
)


def test_only_a_call_of_devloops_own_workflow_is_one_init_would_make(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text(NAMESAKES, "utf-8")
    init_callers(root, Request(("council", "base"), NEW))
    (root / ".github/workflows/ci.yml").write_text(NAMESAKES.replace("someone", "JON-275"), "utf-8")
    with pytest.raises(InitError, match=r"ci.yml \(already calls council.yml"):
        init_callers(root, Request(("council", "base"), NEW))


CALL = "Jon-275/dev-loop/.github/workflows/council.yml@v1"
#: A call of council.yml written in YAML's other forms (review of #175, P3).
HIDDEN_CALLS = {
    "quoted key": f'jobs:\n  c:\n    "uses": {CALL}\n',
    "single-quoted key": f"jobs:\n  c:\n    'uses': {CALL}\n",
    "anchor": f"jobs:\n  c:\n    uses: &call {CALL}\n",
    "alias": f"x-call: &call {CALL}\njobs:\n  c:\n    uses: *call\n",
    "block scalar": f"jobs:\n  c:\n    uses: >-\n      {CALL}\n",
    "quoted # before it": f'jobs: {{c: {{name: "x #y", uses: {CALL}}}}}\n',
    "# with no space before it": f"jobs: {{c: {{name: x#y, uses: {CALL}}}}}\n",
    "escaped slash": f'jobs:\n  c:\n    uses: "{CALL.replace("/", chr(92) + "/", 1)}"\n',
    "hex escape": f'jobs:\n  c:\n    uses: "{CALL.replace("dev", chr(92) + "x64ev")}"\n',
    "unicode escape": f'jobs:\n  c:\n    uses: "{CALL.replace("dev", chr(92) + "u0064ev")}"\n',
    "long unicode escape": (
        f'jobs:\n  c:\n    uses: "{CALL.replace("dev", chr(92) + "U00000064ev")}"\n'
    ),
    "continued line": (
        f'jobs:\n  c:\n    uses: "{CALL.replace("s/c", "s/" + chr(92) + chr(10) + "      c")}"\n'
    ),
}


@pytest.mark.parametrize("text", HIDDEN_CALLS.values(), ids=HIDDEN_CALLS)
def test_a_call_in_any_yaml_form_is_one_init_would_make(tmp_path: Path, text: str) -> None:
    assert _loaded(text)["jobs"]["c"]["uses"] == CALL  # it is a call, as GitHub reads it
    root = _repo(tmp_path)
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text(text, "utf-8")
    before = _tree(tmp_path)
    with pytest.raises(InitError, match=r"ci.yml \(already calls council.yml"):
        init_callers(root, Request(("council",), NEW))
    assert _tree(tmp_path) == before


def test_a_mention_outside_a_comment_refuses_and_says_so(tmp_path: Path) -> None:
    """Init cannot tell a mention from a call without reading YAML, so it fails closed."""
    root = _repo(tmp_path)
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text(f"jobs:\n  a:\n    run: echo {CALL}\n")
    with pytest.raises(InitError, match="names it where init cannot tell it from a call"):
        init_callers(root, Request(("council",), NEW))


def test_a_lookalike_or_a_comment_is_no_call(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text(
        "jobs:\n  a:\n    uses: notJon-275/dev-loop/.github/workflows/council.yml@v1\n"
        f"  b:\n    uses: ./.github/workflows/council.yml  # was {CALL}\n"
        f"# {CALL}\n"
        '  d:\n    name: "\\UFFFFFFFF is no character"\n',
        "utf-8",
    )
    assert init_callers(root, Request(("council",), NEW)).changes


def test_a_call_after_a_quoted_line_starting_with_a_hash_is_not_seen(tmp_path: Path) -> None:
    """The miss ``_same_call``, the docs and the changelog name: pinned, so it stays true."""
    text = f'jobs: {{c: {{name: "a\n  #b", uses: {CALL}}}}}\n'
    assert _loaded(text)["jobs"]["c"]["uses"] == CALL  # GitHub reads a call
    root = _repo(tmp_path)
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text(text, "utf-8")
    assert init_callers(root, Request(("council",), NEW)).changes  # init does not see it


def test_every_file_in_the_way_is_named_whatever_else_is(tmp_path: Path) -> None:
    root = _written(tmp_path / "project", Request(("base",), OLD))
    (root / caller_path("base")).write_bytes(render("base", OLD) + b"# ours now\n")
    (tmp_path / "outside.yml").write_text("name: elsewhere\n", "utf-8")
    (root / ".github/workflows/ci.yml").symlink_to(tmp_path / "outside.yml")
    (root / ".github/workflows/latin.yml").write_bytes("name: café\n".encode("latin-1"))
    call = f"jobs:\n  c:\n    uses: Jon-275/dev-loop/.github/workflows/council.yml@{OLD}\n"
    (root / ".github/workflows/review.yml").write_text(call, "utf-8")
    with pytest.raises(InitError) as refused:
        init_callers(root, Request(("council", "base"), NEW))
    named = re.findall(r"workflows/([a-z-]+\.yml) \(", str(refused.value))
    assert named == ["ci.yml", "devloop-base.yml", "latin.yml", "review.yml"]


def test_a_workflows_folder_that_is_a_link_is_not_listed(tmp_path: Path) -> None:
    (tmp_path / "outside").mkdir()
    _workflows_link(root := _repo(tmp_path / "project"))
    (tmp_path / "outside/ci.yml").write_bytes("name: café\n".encode("latin-1"))
    with pytest.raises(InitError, match=r"^1 workflow file\(s\)"):
        init_callers(root, Request(("base",), NEW))


def test_devloop_toml_is_written_under_the_lock_and_only_while_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write, real_locked = sync._write, sync._locked

    def write(root: Path, rel: str, data: bytes) -> None:
        with pytest.raises(SyncError, match="another devloop sync"), real_locked(root):
            pass  # held by this init, so no other init writes meanwhile
        real_write(root, rel, data)

    @contextmanager
    def locked(root: Path) -> Iterator[None]:
        """Let another init write devloop.toml before this one takes the lock.

        The other init took the lock and finished between this one's first look and its
        taking the lock. A second init never waits for a held lock; it stops, as
        ``write`` above asserts.
        """
        (root / "devloop.toml").write_text(init_module.starter_config() + "# theirs\n", "utf-8")
        with real_locked(root):
            yield

    monkeypatch.setattr(init_module, "_write", write)
    assert init(_repo(tmp_path / "a"))[0].path == "devloop.toml"
    monkeypatch.setattr(init_module, "_locked", locked)
    assert "devloop.toml" not in [change.path for change in init(_repo(tmp_path / "b"))]
    assert (tmp_path / "b/devloop.toml").read_text("utf-8").endswith("# theirs\n")


def test_a_file_changed_after_the_first_look_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _written(tmp_path, Request(("size", "council"), OLD))
    ours = root / caller_path("size")

    def edit_meanwhile(*args: object) -> list[object]:
        ours.write_bytes(ours.read_bytes() + b"# ours now\n")
        return []

    monkeypatch.setattr(init_module, "apply", edit_meanwhile)
    with pytest.raises(InitError, match="changed since devloop wrote it"):
        init_callers(root, Request(("size", "council"), NEW))
    assert ours.read_bytes() == render("size", OLD) + b"# ours now\n"
    assert (root / caller_path("council")).read_bytes() == render("council", OLD)


def test_a_file_devloop_wrote_is_updated_whatever_its_line_endings(tmp_path: Path) -> None:
    root = _written(tmp_path, Request(("size",), OLD))
    ours = root / caller_path("size")
    ours.write_bytes(ours.read_bytes().replace(b"\n", b"\r\n"))
    assert init_callers(root, Request(("size",), OLD)).changes == []
    changed = init_callers(root, Request(("size",), NEW))
    assert [(c.path, c.action) for c in changed.changes] == [(caller_path("size"), "update")]
    assert ours.read_bytes() == render("size", NEW)


def _record(url: str) -> str:
    return f'{{"url": "{url}", "vcs_info": {{"vcs": "git", "commit_id": "{NEW}"}}}}'


class _Installed:
    def __init__(self, record: str | None) -> None:
        self.record = record

    def read_text(self, name: str) -> str | None:
        return self.record if name == "direct_url.json" else None


@pytest.mark.parametrize(
    ("record", "commit"),
    [
        (_record("https://github.com/Jon-275/dev-loop"), NEW),
        (_record("https://github.com/Jon-275/dev-loop.git"), NEW),
        (_record("https://github.com/someone/dev-loop"), None),  # a fork: GitHub serves it
        (_record("https://github.com/Jon-275/dev-loop/pull/1"), None),
        (_record("file:///home/me/dev-loop"), None),
        (_record("https://x"), None),
        ('{"url": "file:///x", "dir_info": {"editable": true}}', None),
        ('{"vcs_info": {"commit_id": "v0.13.0\\n"}}', None),
        ("[]", None),
        ("not json", None),
        (None, None),
    ],
)
def test_the_default_ref_is_the_commit_the_install_records_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str | None, commit: str | None
) -> None:
    monkeypatch.setattr(metadata, "distribution", lambda name: _Installed(record))
    assert init_module.installed_commit() == commit
    if commit is not None:
        outcome = init_callers(_repo(tmp_path), Request(("council",)))
        assert (tmp_path / caller_path("council")).read_bytes() == render("council", commit)
        assert outcome.notes == []  # the templates are that commit's own: nothing unchecked
    else:  # a ref must be given, and it is not taken as checked
        outcome = init_callers(_repo(tmp_path), Request(("council",), NEW))
        assert any(note.startswith(f"not checked: {NEW}") for note in outcome.notes)


def test_the_command_line_writes_reports_and_notes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = str(_repo(tmp_path))
    assert main(["init", "--root", root]) == 0
    assert not (tmp_path / ".github/workflows").exists()  # no caller unless asked for
    assert main(["init", "--root", root, "--ref", NEW]) == 2
    assert main(["init", "--root", root, "--reviewers", "gemini"]) == 2
    assert capsys.readouterr().err.count("need --callers") == 2
    asked = ["--callers", "reviews", "--reviewers", "gemini=A_KEY", "--ref", OLD]
    assert main(["init", "--root", root, *asked]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"create {caller_path('reviews')}"
    assert b"secrets.A_KEY }}" in (tmp_path / caller_path("reviews")).read_bytes()
    (tmp_path / caller_path("reviews")).unlink()
    assert main(["init", "--root", root, "--callers", "council,base", "--ref", TAG]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[:2] == [f"create {caller_path('base')}", f"create {caller_path('council')}"]
    assert out[2].startswith(f"note: {TAG} is a tag, which can be moved")
    assert out[3].startswith(f"note: not checked: {TAG} must be a commit or tag of devloop")
    args = ["init", "--root", root, "--callers", "drift", "--default-branch", "main", "--ref", NEW]
    assert main(args) == 0
    out = capsys.readouterr().out.splitlines()
    assert f"note: {caller_path('base')} is pinned to {TAG}, not {NEW}, and was not written" in (
        line.split(" (")[0] for line in out
    )
    assert main(args) == 0
    assert capsys.readouterr().out.splitlines()[0] == "up to date"
    (tmp_path / caller_path("drift")).write_text("name: ours\n", "utf-8")
    assert main(args) == 2
    assert "Nothing was written" in capsys.readouterr().err


def test_only_the_gate_differs_between_dev_loop_s_callers_and_an_adopter_s() -> None:
    """The mapping does what it says, for the two callers that run the gate, and no more."""
    for name in ("reviews", "review-replies"):
        own = (SHARED / OWN[name]).read_text("utf-8")
        assert "gate-bound.yml" in own and "actions: read" in own
        mapped = _as_adopters(own)
        assert "/gate-bound.yml" not in mapped and "actions: read" not in mapped
        assert "uses: ./.github/workflows/gate.yml" in mapped
        rendered = render(name, NEW, "main", GEMINI).decode("utf-8")
        assert "gate-bound.yml" not in rendered and "actions:" not in rendered
