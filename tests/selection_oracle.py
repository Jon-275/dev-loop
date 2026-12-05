"""Import every test file of this repository and compare what it loads with the graph.

Run by ``test_selection.py`` in a process of its own. Prints JSON: how many test files
were checked, and, per test file, each first-party file it loaded that the import
graph's closure does not hold.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

from devloop.config import Checks  # noqa: E402
from devloop.import_graph import build, closure  # noqa: E402


def first_party() -> dict[str, str]:
    """Return {module name: path from the root} for every loaded module of this repository."""
    found = {}
    for name, module in list(sys.modules.items()):
        where = None if name == "__main__" else getattr(module, "__file__", None)
        if where and Path(where).resolve().is_relative_to(ROOT):
            rel = Path(where).resolve().relative_to(ROOT).as_posix()
            if rel.startswith(("src/", "tests/")):
                found[name] = rel
    return found


def main() -> None:
    """Print what each test file that may be deselected loads beyond its closure."""
    files = subprocess.run(
        ["git", "ls-files"], capture_output=True, text=True, check=True, cwd=ROOT
    ).stdout.split()
    checks = Checks(sources=("src",))
    tests = {f for f in files if f.startswith("tests/") and Path(f).name.startswith("test_")}
    tests = {f for f in tests if f.endswith(".py")}
    graph = build(files, tests, checks, lambda p: (ROOT / p).read_text(encoding="utf-8"))
    before = set(sys.modules)
    missed: dict[str, list[str]] = {}
    for number, test in enumerate(sorted(tests)):
        for name in set(first_party()):
            if name not in before or name.startswith("devloop"):
                del sys.modules[name]
        spec = importlib.util.spec_from_file_location(f"oracle_{number}", ROOT / test)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        loaded = set(first_party().values()) - {test}
        seen = closure(graph, test)
        extra = sorted(loaded - seen)
        if extra and not seen & set(graph.reach):  # an always-run test may load anything
            missed[test] = extra
    print(json.dumps({"checked": len(tests), "missed": missed}))


if __name__ == "__main__":
    main()
