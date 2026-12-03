"""Only the GitHub client opens a connection (design: one GitHub client, invariant I2).

Every Python request that carries a GitHub token goes through
:func:`devloop.github_client.http`, which sends the token only to GitHub's API and
follows no redirect. So no other module under ``src/devloop`` may import a network
module or name a way to open a connection. The exemptions are named, with why, and
each must still need its exemption, so a stale one is noticed.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "devloop"
#: Modules whose only use is to open a connection.
NETWORK_MODULES = frozenset(
    {"urllib.request", "socket", "ssl", "requests", "httpx", "aiohttp", "urllib3"}
)
#: Names that open a connection (``http.client`` is allowed for its exception classes).
OPENERS = frozenset(
    {
        "urlopen",
        "build_opener",
        "OpenerDirector",
        "HTTPConnection",
        "HTTPSConnection",
        "create_connection",
    }
)
EXEMPT = {
    # The one sender to GitHub.
    "github_client.py": "the GitHub client",
    # The model providers' sender: their own hosts and keys, never a GitHub token.
    "review/http.py": "the model APIs' sender",
    # devloop size's label read, until it goes through the client (decision 0012).
    "github.py": "devloop size's label read",
}


def _opens(path: Path) -> list[str]:
    """Return what in ``path`` imports a network module or names a way to connect."""
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name in NETWORK_MODULES]
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            if node.module in NETWORK_MODULES:
                found.append(node.module)
            found += [a.name for a in node.names if a.name in OPENERS]
            if node.module == "urllib" and any(a.name == "request" for a in node.names):
                found.append("urllib.request")
        elif isinstance(node, ast.Attribute) and node.attr in OPENERS:
            found.append(node.attr)
        elif isinstance(node, ast.Name) and node.id in OPENERS:
            found.append(node.id)
    return found


def _modules() -> dict[str, Path]:
    """Return every source module by its path under ``src/devloop``."""
    return {
        path.relative_to(SRC).as_posix(): path
        for path in SRC.rglob("*.py")
        if "bench/project" not in path.as_posix()
    }


def test_no_module_but_the_client_opens_a_connection() -> None:
    opening = {name: _opens(path) for name, path in _modules().items() if name not in EXEMPT}
    assert {name: found for name, found in opening.items() if found} == {}


def test_each_exemption_is_still_needed() -> None:
    modules = _modules()
    assert {name: bool(_opens(modules[name])) for name in EXEMPT} == dict.fromkeys(EXEMPT, True)


def test_the_scan_sees_each_way_to_connect(tmp_path: Path) -> None:
    lines = [
        "import socket",
        "from urllib import request",
        "import urllib.request",
        "from http.client import HTTPSConnection",
        "x = http.client.HTTPConnection",
        "y = urlopen",
    ]
    for line in lines:
        (tmp_path / "m.py").write_text(line + "\n", encoding="utf-8")
        assert _opens(tmp_path / "m.py"), line
    (tmp_path / "m.py").write_text("import http.client\nE = http.client.HTTPException\n")
    assert _opens(tmp_path / "m.py") == []


def test_the_client_imports_nothing_from_the_review() -> None:
    tree = ast.parse((SRC / "github_client.py").read_text(encoding="utf-8"))
    imported = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert not [name for name in imported if name.startswith("devloop.review")]


def test_the_review_s_error_is_the_client_s() -> None:
    """Seven ``except ReviewError`` sites catch the client's errors: one class, two names."""
    from devloop import errors, github_client
    from devloop.review import model

    assert model.ReviewError is errors.ReviewError
    assert issubclass(github_client.Unavailable, model.ReviewError)
