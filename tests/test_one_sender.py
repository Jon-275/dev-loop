"""Only the GitHub client opens a connection (design: one GitHub client, invariant I2).

Every Python request that carries a GitHub token goes through
:func:`devloop.github_client.http`, which sends the token only to GitHub's API and
follows no redirect. So no other module under ``src/devloop`` may import a network
module or name a way to open a connection. The exemptions are named, with why, and
each must still need its exemption, so a stale one is noticed.

Out of scope: a program or a module name held in a variable and started or imported
later (``tool = "curl"; run([tool, url])``); only a name written where it is used is seen,
and ``import_module`` with a name it cannot read is reported as it is.
"""

from __future__ import annotations

import ast
import posixpath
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
        "open_connection",
    }
)
#: Functions that import a module named by a string: one naming a network module opens
#: a connection as plainly as an import statement.
IMPORTERS = frozenset({"import_module", "__import__"})
#: Programs that send a request when a command line starts them: ``gh`` with its own
#: token and host, ``curl`` and ``wget`` with whatever they are given.
SENDING_PROGRAMS = frozenset({"gh", "curl", "wget"})
#: ``env``'s short options that take a value (GNU and BSD): unset, chdir, split, path,
#: argv0. Every other option is one word.
ENV_VALUES = frozenset("uCSPa")
#: ``env``'s long options that take a value.
ENV_LONG_VALUES = frozenset({"--unset", "--chdir", "--split-string", "--argv0"})
EXEMPT = {
    # The one sender to GitHub.
    "github_client.py": "the GitHub client",
    # The model providers' sender: their own hosts and keys, never a GitHub token.
    "review/http.py": "the model APIs' sender",
}
#: Modules that run the GitHub CLI and nothing else that connects: ``gh`` reads its own
#: login and host, so devloop's token and the client's host rule are not involved. Only
#: running ``gh`` is allowed there; anything else these modules open is still found.
RUNS_GH = {
    "council_status.py": "_gh: finds the token and repository for a maintainer's report",
    "main_health.py": "reads the default branch's checks for devloop main-health",
    "pr_open.py": "lists a branch's pull requests before a push",
}


def _opens(path: Path) -> list[str]:
    """Return what in ``path`` imports a network module or names a way to connect."""
    found: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    importers = IMPORTERS | {
        alias.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name in IMPORTERS and alias.asname
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if _network(a.name)]
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            if _network(node.module):
                found.append(node.module)
            found += [a.name for a in node.names if a.name in OPENERS]
            if node.module == "urllib" and any(a.name == "request" for a in node.names):
                found.append("urllib.request")
        elif isinstance(node, ast.Attribute) and node.attr in OPENERS:
            found.append(node.attr)
        elif isinstance(node, ast.Name) and node.id in OPENERS:
            found.append(node.id)
        elif isinstance(node, ast.Call):
            found += _imported(node, importers)
        elif isinstance(node, (ast.List, ast.Tuple)) and node.elts:
            found += _program(_words(node.elts))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and " " in node.value:
            found += _program(node.value.split())  # a command line in one string, for a shell
    return found


def _network(module: str) -> bool:
    """Return whether ``module`` is a network module or one of its submodules."""
    return any(module == m or module.startswith(f"{m}.") for m in NETWORK_MODULES)


def _imported(call: ast.Call, importers: set[str] | frozenset[str]) -> list[str]:
    """Return the network module a call to ``import_module`` (or an alias of it) names."""
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name not in importers:
        return []
    named = [k.value for k in call.keywords if k.arg == "name"]  # name='socket'
    if call.args or named:
        first = call.args[0] if call.args else named[0]
    elif any(k.arg is None for k in call.keywords):  # **names: named at run time
        return [f"{name}(...)"]
    else:
        return []
    if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
        return [f"{name}(...)"]  # a module named at run time could be any of them
    return [first.value] if _network(first.value) else []


def _words(elements: list[ast.expr]) -> list[str]:
    """Return the leading words of a command line written as a list: its literal strings."""
    words: list[str] = []
    for element in elements:
        if not isinstance(element, ast.Constant) or not isinstance(element.value, str):
            break
        words.append(element.value)
    return words


def _program(words: list[str]) -> list[str]:
    """Return the sending program a command line starts: ``gh``, ``/usr/bin/curl``.

    The program is the first word's last part; after ``env``, its options and
    ``NAME=value`` settings are passed over to the program it starts (:func:`_after_env`).
    """
    if words and posixpath.basename(words[0]) == "env":
        return _program(_after_env(words[1:]))
    program = posixpath.basename(words[0]) if words else ""
    return [f"runs {program}"] if program in SENDING_PROGRAMS else []


def _after_env(words: list[str]) -> list[str]:
    """Return the command line ``env`` starts, after its options and settings.

    An option that takes a value (:data:`ENV_VALUES`, :data:`ENV_LONG_VALUES`) takes the
    rest of its word, or else the next word: ``-u NAME``, ``-uNAME``, ``-iu NAME``,
    ``--unset NAME``, ``--unset=NAME``. ``-S`` (``--split-string``) splits its value
    into words, which come first. ``--`` ends the options.
    """
    rest = list(words)
    while rest:
        word, rest = rest[0], rest[1:]
        value: str | None = None
        if word == "--":
            return rest
        if word.startswith("--"):
            option, equals, given = word.partition("=")
            if option in ENV_LONG_VALUES:
                value = given if equals else None
                if not equals:
                    value, rest = (rest[0], rest[1:]) if rest else ("", [])
            split = option == "--split-string"
        elif word.startswith("-"):
            letters = word[1:]
            at = next((i for i, c in enumerate(letters) if c in ENV_VALUES), None)
            split = at is not None and letters[at] == "S"
            if at is not None:
                value = letters[at + 1 :]
                if not value:
                    value, rest = (rest[0], rest[1:]) if rest else ("", [])
        elif "=" in word:
            continue  # NAME=value
        else:
            return [word, *rest]
        if split and value:
            rest = value.split() + rest
    return []


def _modules() -> dict[str, Path]:
    """Return every source module by its path under ``src/devloop``."""
    return {
        path.relative_to(SRC).as_posix(): path
        for path in SRC.rglob("*.py")
        if "bench/project" not in path.as_posix()
    }


def _unexempt(name: str, path: Path) -> list[str]:
    """Return what ``path`` opens beyond its exemption: running ``gh``, where it is named."""
    found = _opens(path)
    return [one for one in found if one != "runs gh"] if name in RUNS_GH else found


def test_no_module_but_the_client_opens_a_connection() -> None:
    opening = {name: _unexempt(name, path) for name, path in _modules().items()}
    assert {name: found for name, found in opening.items() if found and name not in EXEMPT} == {}


def test_each_exemption_is_still_needed() -> None:
    modules = _modules()
    assert {name: bool(_opens(modules[name])) for name in EXEMPT} == dict.fromkeys(EXEMPT, True)
    assert {name: "runs gh" in _opens(modules[name]) for name in RUNS_GH} == dict.fromkeys(
        RUNS_GH, True
    )


def test_the_scan_sees_each_way_to_connect(tmp_path: Path) -> None:
    lines = [
        "import socket",
        "from urllib import request",
        "import urllib.request",
        "from http.client import HTTPSConnection",
        "x = http.client.HTTPConnection",
        "y = urlopen",
        "asyncio.open_connection('h', 443)",
        "importlib.import_module('socket')",
        "importlib.import_module('urllib.request')",
        "__import__('ssl')",
        "importlib.import_module(name)",
        "subprocess.run(['curl', url])",
        "subprocess.run(('wget', url))",
        "subprocess.run('curl -s ' + url, shell=True)",
        "args = ['gh', 'api', url]",
        "import requests.adapters",
        "from requests.adapters import HTTPAdapter",
        "from importlib import import_module as im\nim('socket')",
        "subprocess.run(['/usr/bin/curl', u])",
        "subprocess.run(['env', 'curl', u])",
        "subprocess.run(['env', '-i', 'A=1', '/bin/wget', u])",
        "subprocess.run('env A=1 curl -s ' + u, shell=True)",
        "importlib.import_module(name='socket')",
        "__import__(name='ssl')",
        "importlib.import_module(**names)",
        "subprocess.run(['env', '-u', 'HTTP_PROXY', 'curl', u])",
        "subprocess.run(['env', '--unset', 'HTTP_PROXY', 'wget', u])",
        "subprocess.run(['env', '--unset=HTTP_PROXY', 'curl', u])",
        "subprocess.run(['env', '-uHTTP_PROXY', 'curl', u])",
        "subprocess.run(['env', '-iu', 'HTTP_PROXY', 'curl', u])",
        "subprocess.run(['env', '-C', '/tmp', 'gh', 'api', u])",
        "subprocess.run(['env', '--chdir', '/tmp', 'curl', u])",
        "subprocess.run(['env', '-S', 'curl -s', u])",
        "subprocess.run(['env', '--split-string', 'A=1 wget -q', u])",
        "subprocess.run(['env', '-S', '-u X curl', u])",
        "subprocess.run(['env', '--', 'curl', u])",
        "subprocess.run('env -u HTTP_PROXY curl -s ' + u, shell=True)",
    ]
    for line in lines:
        (tmp_path / "m.py").write_text(line + "\n", encoding="utf-8")
        assert _opens(tmp_path / "m.py"), line
    (tmp_path / "m.py").write_text("import http.client\nE = http.client.HTTPException\n")
    assert _opens(tmp_path / "m.py") == []
    (tmp_path / "m.py").write_text(
        "importlib.import_module('json')\nrun(['git', 'log'])\nrun(['env', '/usr/bin/git'])\n"
        "run(['env', '-u', 'curl', 'git', 'log'])\nrun(['env', '-C', 'gh', 'git'])\n"
        "run(['env', '-S', 'git log', 'curl'])\nimportlib.import_module(name='json')\n"
    )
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
