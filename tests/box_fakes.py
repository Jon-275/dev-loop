"""An owner's clone, a box clone, the bundles a box hands back, and a fake box backend.

The bundles are real git: an honest one, and one of each kind the import must refuse.
The fake backend keeps its boxes in memory and, when given a random source, fails,
kills the loop before or after its own step, or leaves a folder the loop never named.
"""

from __future__ import annotations

import os
import random
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TypeVar

from devloop.run.box import MAX_STATUS, BoxError, Exported, Ran

T = TypeVar("T")
#: Each kind of bundle a box can hand back; only ``honest`` may be accepted.
KINDS = (
    "honest",
    "other-history",
    "rewind",
    "dotgit",
    "malformed",
    "missing-prerequisite",
    "two-heads",
    "bomb",
    "hidden-bomb",
    "known-bomb",
    "no-pack",
)
#: The unpacked cap the tests use: a ``bomb`` unpacks to more, any other bundle to less.
UNPACKED = 2**20


def run(cwd: Path, *args: str, data: bytes = b"") -> str:
    """Run git in ``cwd`` with a fixed identity, feeding it ``data``; return its output."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid")
    env.update(GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], input=data, env=env, check=True, capture_output=True
    )
    return done.stdout.decode().strip()


def owner(tmp: Path) -> tuple[Path, Path, str]:
    """Make the owner's clone (two commits) and a box clone of it; return both and the head."""
    clone, box = tmp / "owner", tmp / "box"
    run(tmp, "init", "-q", "-b", "main", str(clone))
    for number in (1, 2):
        (clone / "f").write_text(f"{number}\n")
        run(clone, "add", "f")
        run(clone, "commit", "-qm", f"c{number}")
    run(tmp, "clone", "-q", "--no-hardlinks", str(clone), str(box))
    return clone, box, run(clone, "rev-parse", "HEAD")


def _tree(box: Path, name: str, content: bytes) -> str:
    """Write a tree holding one file ``name`` in ``box``; return its id."""
    blob = run(box, "hash-object", "-w", "--stdin", data=content)
    return run(box, "mktree", data=f"100644 blob {blob}\t{name}\n".encode())


def bundle(box: Path, given: str, kind: str, serial: int) -> bytes:
    """Return a bundle of ``kind``, made in ``box`` from the head it was ``given``."""

    def commit(tree: str, *parents: str) -> str:
        """Write a commit of ``tree`` on ``parents``."""
        return run(box, "commit-tree", tree, *(f"-p{p}" for p in parents), "-m", f"s{serial}")

    tree = _tree(box, "f", f"work {serial}\n".encode())
    base: str | None = given
    extra: list[str] = []
    if kind == "honest":
        head = commit(tree, given)
    elif kind == "other-history":
        head, base = commit(tree), None
    elif kind == "rewind":
        base = run(box, "rev-parse", f"{given}^")
        head = commit(tree, base)
    elif kind == "dotgit":
        head = commit(_tree(box, ".GIT", b"x\n"), given)
    elif kind == "malformed":
        raw = f"tree {tree}\nparent {given}\nauthor nobody\ncommitter nobody\n\ns{serial}\n"
        head = run(
            box, "hash-object", "-t", "commit", "--literally", "-w", "--stdin", data=raw.encode()
        )
    elif kind == "missing-prerequisite":
        base = commit(tree, given)
        head = commit(_tree(box, "f", f"more {serial}\n".encode()), base)
    elif kind == "two-heads":
        head = commit(tree, given)
        run(box, "update-ref", "refs/heads/extra", head)
        extra = ["refs/heads/extra"]
    elif kind == "no-pack":  # its header ends with no blank line, and no pack follows
        return f"# v2 git bundle\n-{given}\n{commit(tree, given)} HEAD\n".encode()
    elif kind.endswith("-bomb"):  # its pack also carries a bomb it never uses
        head = commit(tree, given) if kind == "hidden-bomb" else given  # known: the clone has it
        bomb = run(box, "hash-object", "-w", "--stdin", data=bytes(UNPACKED + serial))
        names = run(box, "rev-list", "--objects", "--no-object-names", head, f"^{given}")
        packed = subprocess.run(
            ["git", "-C", str(box), "pack-objects", "--stdout"],
            input=f"{names}\n{bomb}\n".lstrip().encode(),
            capture_output=True,
            check=True,
        )
        return f"# v2 git bundle\n-{given}\n{head} HEAD\n\n".encode() + packed.stdout
    else:  # a bomb: small as a bundle, larger than the cap once unpacked
        head = commit(_tree(box, "f", bytes(UNPACKED + serial)), given)
    run(box, "update-ref", "--no-deref", "HEAD", head)
    out = box.parent / f"{box.name}-{serial}.bundle"
    run(box, "bundle", "create", "-q", str(out), "HEAD", *extra, *([f"^{base}"] if base else []))
    return out.read_bytes()


class Crash(BaseException):
    """The loop was killed here (SIGKILL): nothing after this point of the run happens."""


class FakeBox:
    """A box backend in memory; with ``rng``, it fails, crashes and leaves strays."""

    name = "fake"
    isolated = True

    def __init__(self, repo: Path, rng: random.Random | None = None) -> None:
        """Hand back bundles made in ``repo``; ``rng`` turns faults on."""
        self.repo, self.rng = repo, rng
        self.held: dict[str, str] = {}  # box id -> the head it was given
        self.serial = 0
        self.calls: list[tuple[str, str]] = []
        #: The verbs that fail every time, and the kind of bundle to export without ``rng``.
        self.broken: set[str] = set()
        self.kind = "honest"
        #: The kind of bundle each box last handed back.
        self.exported: dict[str, str] = {}

    def _step(self, verb: str, box: str, effect: Callable[[], T]) -> T:
        """Do one verb's ``effect``, unless a random fault comes before or after it."""
        self.calls.append((verb, box))
        if verb in self.broken:
            raise BoxError(f"the fake box cannot {verb}")
        fault = (
            self.rng.choice(("ok",) * 12 + ("error", "before", "after", "stray"))
            if self.rng
            else "ok"
        )
        if fault == "error":
            raise BoxError(f"the fake box could not {verb}")
        if fault == "before":
            raise Crash
        if fault == "stray":
            self.held["build-" + "f" * 40] = ""
        result = effect()
        if fault == "after":
            raise Crash
        return result

    def prepare(self, box: str, bundle: bytes, given: str, files: Mapping[str, bytes]) -> None:
        """Hold ``box``, given ``given``."""
        self._step("prepare", box, lambda: self.held.__setitem__(box, given))

    def run(self, box: str, argv: Sequence[str], seconds: float) -> Ran:
        """Run nothing; say it exited 0."""
        return self._step("run", box, lambda: Ran("exited", 0))

    def export(self, box: str, cap: int) -> Exported:
        """Hand back a bundle of a random kind, or one over ``cap``."""
        self.serial += 1
        choices = KINDS + ("honest",) * 4 + ("oversize", "nothing")
        kind = self.rng.choice(choices) if self.rng else self.kind
        self.exported[box] = kind
        if kind == "oversize":
            return self._step("export", box, lambda: Exported(b"x" * (cap + 1), ""))
        if kind == "wide-status":  # fewer characters than the cap, more bytes
            return self._step("export", box, lambda: Exported(None, "\u00e9" * (MAX_STATUS - 1)))
        if kind == "nothing":
            return self._step("export", box, lambda: Exported(None, ""))
        data = bundle(self.repo, self.held[box], kind, self.serial)
        return self._step("export", box, lambda: Exported(data, " M f\n"))

    def reap(self, box: str) -> None:
        """Nothing runs in a fake box."""
        self._step("reap", box, lambda: None)

    def destroy(self, box: str) -> None:
        """Forget ``box``."""
        self._step("destroy", box, lambda: self.held.pop(box, None))

    def present(self) -> list[str]:
        """Return every box held, named by the loop or not."""
        self.calls.append(("present", ""))
        if "present" in self.broken:
            raise BoxError("the fake box cannot list its boxes")
        return sorted(self.held)
