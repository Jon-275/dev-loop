"""Only the GitHub client opens a connection (design: one GitHub client, invariant I2).

Every Python request that carries a GitHub token goes through
:func:`devloop.github_client.http`, which sends the token only to GitHub's API and
follows no redirect. So no other module under ``src/devloop`` may import a network
module or name a way to open a connection. The exemptions are named, with why, and
each must still need its exemption, so a stale one is noticed.

A sending program is seen however a command line starts it: directly, through ``env``,
a wrapper (``timeout``, ``sudo``) or a shell's script, as ``os.spawn*`` or ``os.exec*``
arguments, or after a spread (``[*prefix, "curl"]``). A string is read as a script only
where it reaches a shell: a ``shell=True`` argument, ``os.system``, ``os.popen``,
``getoutput``, ``create_subprocess_shell``, a shell's ``-c`` word, or the program of
``run`` or ``Popen``. A script is not parsed: any word in it that names a sending
program counts, which over-reports by design (fail closed). Any other string counts
only when its first word is a sending program, so a message that names one later is
no finding. Code in a string (``exec``,
``eval``, ``compile``, ``python -c``) is scanned as code, and code the scan cannot read
is reported. A wrapper's options are not parsed: every word after it may start the
program, so ``sudo -u gh ls`` is reported too (fail closed).

Out of scope: a program or a module name held in a variable and started or imported
later (``tool = "curl"; run([tool, url])``), or built at run time (``"cu" + "rl"``, an
escape); only a name written where it is used is seen, and ``import_module`` with a
name it cannot read is reported as it is. Also out of scope: ``getattr(os, "system")``;
a choice between programs (``"curl" if a else "git"``); a program found or built by a
call (``shutil.which("curl")``, ``Path("/usr/bin/curl")``); a script held in a variable
whose first word is not the program (``cmd = "cd x; curl " + u``); aliases of
``subprocess.run`` or ``os.system`` (``from os import system as s``); ``-cimport``
written as one word; brace expansion (``{curl,-s,x}``); ``__builtins__.exec``;
``python -m webbrowser``; ``git``, ``ssh`` and other
programs that connect but are not ``gh``, ``curl`` or ``wget``; files that are not
Python (templates, scripts); and modules outside ``src/devloop``.
"""

from __future__ import annotations

import ast
import functools
import posixpath
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "devloop"
#: Modules whose only use is to open a connection.
NETWORK_MODULES = frozenset(
    {
        "urllib.request",
        "socket",
        "ssl",
        "requests",
        "httpx",
        "aiohttp",
        "urllib3",
        "ftplib",
        "smtplib",
        "imaplib",
        "poplib",
        "xmlrpc.client",
        "webbrowser",
        "multiprocessing.connection",
        "pycurl",
        "websockets",
    }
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
#: Programs that start another program named in their own arguments.
WRAPPERS = frozenset(
    "timeout sudo doas nice nohup stdbuf setsid xargs command exec time ionice taskset chrt "
    "flock chroot caffeinate busybox eval watch parallel find uv uvx pipx npx".split()
)
#: Programs that run a script: each word after them may be one (``bash -c "..."``).
SHELLS = frozenset("sh bash zsh dash ksh mksh fish csh tcsh su script".split())
#: Programs that run code given on their command line, which this scan cannot read.
OTHER_CODE = frozenset("node perl ruby pwsh powershell php deno bun osascript".split())
#: Their options that take code: ``node -e``, ``pwsh -Command``.
CODE_FLAGS = frozenset("-e -E -c -r -p --eval --print -Command -command".split())
#: Functions that run a string as a shell script.
SHELL_SINKS = frozenset({"system", "popen", "getoutput", "getstatusoutput"})
SHELL_SINKS |= {"create_subprocess_shell"}
#: ``subprocess`` functions that take a command line: a string there is a program.
RUNNERS = frozenset({"run", "Popen", "call", "check_call", "check_output"})
#: Functions whose string arguments, in order, are a command line (``os.execlp``).
EXECUTORS = re.compile(r"(?:exec|spawn)[lv]p?e?|posix_spawnp?|spawn|(?:create_)?subprocess_exec")
#: Built-in functions that run code given as a string.
CODE_RUNNERS = frozenset({"exec", "eval", "compile"})
#: A word in a command line that came from a spread of something unknown: every word
#: after it may be the program.
SPREAD = "\0*"
EXEMPT = {
    # The one sender to GitHub.
    "github_client.py": "the GitHub client",
    # The model providers' sender: their own hosts and keys, never a GitHub token.
    "review/http.py": "the model APIs' sender",
}
#: What a module in :data:`RUNS_GH` may hold: a run of ``gh``, and a string (a message)
#: that starts with ``gh``. Only a run keeps the exemption needed.
GH_ALLOWED = frozenset({"runs gh", "a string starts gh"})
#: Modules that run the GitHub CLI and nothing else that connects: ``gh`` reads its own
#: login and host, so devloop's token and the client's host rule are not involved. Only
#: running ``gh`` is allowed there; anything else these modules open is still found.
RUNS_GH = {
    "council_status.py": "_gh: finds the token and repository for a maintainer's report",
    "main_health.py": "reads the default branch's checks for devloop main-health",
    "pr_open.py": "lists a branch's pull requests before a push",
    "run/github.py": "devloop run's pull requests, statuses and replies, with the owner's login",
}
#: Single sites, each read by hand, whose finding is allowed: (module, the stripped text
#: of the finding's line, the finding) and how many times it is found there. Never a
#: whole module; each must still be found exactly that often, so a stale one is noticed.
SITES = {
    ("bench/checks.py", '[sys.executable, "-B", "-c", probe],', "runs python -c (code not read)"): (
        1,
        "old_records_load: the probe is a literal written just above, importing only ledger",
    ),
    (
        "bench/hidden.py",
        'exec(compile(source, str(_path(name)), "exec"), module.__dict__)',
        "exec(...)",
    ): (
        1,
        "hidden._ids: runs a hidden-tests module of devloop's own package, read before any "
        "agent starts, only to list its test names; no test runs and nothing connects",
    ),
    (
        "bench/hidden.py",
        'exec(compile(source, str(_path(name)), "exec"), module.__dict__)',
        "compile(...)",
    ): (
        1,
        "hidden._ids: compiles that same module of devloop's own package for the exec beside it",
    ),
    (
        "bench/hidden.py",
        'command = [sys.executable, *FLAGS, "-c", RUNNER, str(copy), str(source), str(out)]',
        "runs python -c (code not read)",
    ): (
        1,
        "hidden._run: RUNNER is a literal in the module, using only json, sys, unittest and "
        "collections.abc; it runs the hidden tests on the agent's code under python -I -S -B "
        "in the minimal environment, and opens no connection of its own",
    ),
}


def _opens(path: Path) -> list[str]:
    """Return what in ``path`` imports a network module or names a way to connect."""
    return _scan(path.read_text(encoding="utf-8"))


def _scan(source: str) -> list[str]:
    """Return what Python ``source`` imports or runs that connects; unreadable code too."""
    return [one for _, one in _sites(source)]


def _sites(source: str) -> list[tuple[int, str]]:
    """Return each finding of :func:`_scan` with the line it was found on."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [(0, "code that does not parse")]
    found: list[str] = []
    lines: list[int] = []
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    importers = IMPORTERS | {
        a.asname for n in imports for a in n.names if a.name in IMPORTERS and a.asname
    }
    executors: set[str] = {
        alias.asname
        for node in imports
        if node.module == "os"
        for alias in node.names
        if EXECUTORS.fullmatch(alias.name) and alias.asname
    }
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if _network(a.name)]
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            found += [a.name for a in node.names if a.name in OPENERS]
            if _network(node.module):
                found.append(node.module)
            else:  # from urllib import request
                found += [m for a in node.names if _network(m := f"{node.module}.{a.name}")]
        elif isinstance(node, ast.Attribute) and node.attr in OPENERS:
            found.append(node.attr)
        elif isinstance(node, ast.Name) and node.id in OPENERS:
            found.append(node.id)
        elif isinstance(node, ast.Call):
            found += _imported(node, importers) + _called(node, executors)
        elif isinstance(node, (ast.List, ast.Tuple)) and node.elts:
            found += _starts(_words(node.elts))
        elif (text := _text(node)) is not None and id(node) not in docstrings:
            if " " in text:  # a command line in one string, perhaps for a shell
                found += _prose(text.split())
        lines += [getattr(node, "lineno", 0)] * (len(found) - len(lines))
    return list(zip(lines, found, strict=True))


def _network(module: str) -> bool:
    """Return whether ``module`` is a network module or one of its submodules."""
    return any(module == m or module.startswith(f"{m}.") for m in NETWORK_MODULES)


def _text(node: ast.AST) -> str | None:
    """Return the text of a string or bytes literal, or ``None`` for anything else.

    An f-string with no placeholder (``f"curl"``) is a literal too.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        value = node.value
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    if isinstance(node, ast.JoinedStr) and all(isinstance(v, ast.Constant) for v in node.values):
        return "".join(t for v in node.values if (t := _text(v)) is not None)
    return None


def _strings(node: ast.AST) -> list[str]:
    """Return the literal text in an expression, outside any call it makes.

    ``"cd x; curl " + u`` gives ``"cd x; curl "``; ``main("gh")`` gives nothing, as what
    a call returns is not its argument.
    """
    if isinstance(node, ast.Call):
        return []
    if (text := _text(node)) is not None:
        return [text]
    return [t for child in ast.iter_child_nodes(node) for t in _strings(child)]


def _prose(words: list[str]) -> list[str]:
    """Return the sending program a string starts with, directly or after ``env``.

    Any string may be a command line held for later, so one that starts with a sending
    program is reported. Only its first word counts, so a message that names a program
    later (``"Run gh auth login"``) is not one. It is reported apart from a run, so a
    message alone never keeps an exemption for running ``gh`` alive.
    """
    if words and posixpath.basename(words[0]) == "env":
        return _prose(_after_env(words[1:]))
    program = posixpath.basename(words[0]) if words else ""
    return [f"a string starts {program}"] if program in SENDING_PROGRAMS else []


def _name(call: ast.Call) -> str:
    """Return the name a call is made by: ``run`` for ``subprocess.run(...)``."""
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _imported(call: ast.Call, importers: set[str] | frozenset[str]) -> list[str]:
    """Return the network module a call to ``import_module`` (or an alias of it) names."""
    name = _name(call)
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


def _called(call: ast.Call, executors: set[str]) -> list[str]:
    """Return what a call runs: code in a string, a shell script, or a command line.

    ``exec``, ``eval`` and ``compile`` count only as built-ins (a bare name or
    ``builtins.``), never ``re.compile``.
    """
    name, func = _name(call), call.func
    builtin = isinstance(func, ast.Name) or (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "builtins"
    )
    if name in CODE_RUNNERS and builtin:
        code = _text(call.args[0]) if call.args else None
        return [f"{name}(...)"] if code is None else _scan(code)
    found = [
        one
        for k in call.keywords
        if k.arg == "executable" and (program := _text(k.value)) is not None
        for one in _starts((program,))
    ]
    if EXECUTORS.fullmatch(name) or name in executors:
        words = _words(call.args)  # an unknown word keeps its place, as None
        while words and words[0] is None:  # a mode first (os.P_WAIT), or a path held in a name
            words = words[1:]
        found += _starts(words)
    shell = any(
        k.arg == "shell" and not (isinstance(k.value, ast.Constant) and not k.value.value)
        for k in call.keywords
    )
    given = [k.value for k in call.keywords if k.arg == "args"]  # run(args="gh")
    first = call.args[0] if call.args else (given[0] if given else None)
    if first is not None and (
        name in SHELL_SINKS
        or shell
        or (name in RUNNERS and not isinstance(first, (ast.List, ast.Tuple)))
    ):
        found += [one for text in _strings(first) for one in _script(text)]
    return found


def _words(elements: list[ast.expr]) -> tuple[str | None, ...]:
    """Return a command line written as a list: each literal word, else ``None``.

    A spread of a literal list is read in place; a spread of anything else is
    :data:`SPREAD`, after which any word may be the program.
    """
    words: list[str | None] = []
    for element in elements:
        if isinstance(element, ast.Starred):
            inner = element.value
            if isinstance(inner, (ast.List, ast.Tuple)):
                words += _words(inner.elts)
            else:
                words.append(SPREAD)
        elif isinstance(element, ast.Attribute) and ast.unparse(element) == "sys.executable":
            words.append("python")
        else:
            words.append(_text(element))
    return tuple(words)


@functools.cache
def _starts(words: tuple[str | None, ...]) -> list[str]:
    """Return the sending program a command line starts: ``gh``, ``/usr/bin/curl``.

    The program is the first word's last part, in any case. After ``env``, its options
    and ``NAME=value`` settings are passed over to the program it starts
    (:func:`_after_env`). After a wrapper, a shell or a spread, every later word may
    start the program, and a shell's ``-c`` word is a script. ``python -c`` code is scanned;
    other code on a command line is reported, as it cannot be read. A first word that is
    not written out (a variable) is out of reach.
    """
    if not words or words[0] is None:
        return []
    if words[0] == SPREAD:
        return _anywhere(words[1:])
    program = _program_name(words[0])
    rest = words[1:]
    if program == "env":
        known = next((at for at, w in enumerate(rest) if w is None or w == SPREAD), len(rest))
        written = [w for w in rest[:known] if w is not None]
        return _starts(tuple(_after_env(written))) + _anywhere(rest[known + 1 :])
    if program in SENDING_PROGRAMS:
        return [f"runs {program}"]
    if program in WRAPPERS:
        return _anywhere(rest)
    if program in SHELLS:
        scripts = [
            script
            for option, script in zip(rest, rest[1:], strict=False)
            if option and re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*|--command", option) and script
        ]
        return _anywhere(rest) + [one for script in scripts for one in _script(script)]
    if re.fullmatch(r"python[0-9.]*", program) and "-c" in rest:
        code = rest[rest.index("-c") + 1] if rest.index("-c") + 1 < len(rest) else None
        return _scan(code) if code and code != SPREAD else [f"runs {program} -c (code not read)"]
    if program in OTHER_CODE and any(w in CODE_FLAGS for w in rest):
        return [f"runs {program} (code on its command line is not read)"]
    return []


def _anywhere(words: tuple[str | None, ...]) -> list[str]:
    """Return what a command line starts if any of its words may be the program."""
    return [one for at in range(len(words)) for one in _starts(words[at:])]


def _script(text: str) -> list[str]:
    """Return what a shell script may start: any word in it that names a sending program.

    A script is not parsed (fail closed). Its quotes and backslashes are taken away, and
    it is split at white space and every shell operator, so each word anywhere in it is
    judged: a quoted ``"curl"``, an argument (``echo curl``), a comment, a word glued to
    an operator, a command glued to ``env -S`` (``-Scurl``). Code given to an interpreter
    in the script (``python -c``, ``node -e``) is reported, as it cannot be read. This
    over-reports at a shell sink by design (see :data:`SINK_OVER_REPORTED`); a real site
    that trips it goes in :data:`SITES`.
    """
    words = [w for w in re.split(r"[\s;&|()`{}<>$=#!]+", re.sub(r"[\"'\\]", "", text)) if w]
    # env's -S takes the rest of its word as a command line: -Scurl, -iScurl (and
    # --split-string=curl, already split at "=").
    words += [m[1] for w in words if (m := re.fullmatch(r"-[A-Za-z]*S(.+)", w))]
    names = {_program_name(word) for word in words}
    found = [f"runs {program}" for program in sorted(names & SENDING_PROGRAMS)]
    interpreters = {n for n in names if re.fullmatch(r"python[0-9.]*", n) or n in OTHER_CODE}
    if interpreters and any(w in CODE_FLAGS or w.startswith("-c") for w in words):
        found.append("runs code in a shell script (not read)")
    return found


def _program_name(word: str) -> str:
    """Return the program a word names: its last part, lower case, without ``.exe``."""
    return posixpath.basename(word).lower().removesuffix(".exe")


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
    """Return what ``path`` opens beyond its exemptions: ``gh`` where named, and :data:`SITES`."""
    found = [one for one in _opens(path) if name not in RUNS_GH or one not in GH_ALLOWED]
    for (module, _, finding), (count, _why) in SITES.items():
        if module == name:
            for _ in range(min(count, found.count(finding))):
                found.remove(finding)
    return found


def _site_counts() -> dict[tuple[str, str, str], int]:
    """Return how often each site in :data:`SITES` is found on a line with its text."""
    modules = _modules()
    counts = {}
    for module, text, finding in SITES:
        source = modules[module].read_text(encoding="utf-8")
        rows = source.splitlines()
        counts[module, text, finding] = sum(
            1
            for line, one in _sites(source)
            if one == finding and 0 < line <= len(rows) and rows[line - 1].strip() == text
        )
    return counts


def test_no_module_but_the_client_opens_a_connection() -> None:
    opening = {name: _unexempt(name, path) for name, path in _modules().items()}
    assert {name: found for name, found in opening.items() if found and name not in EXEMPT} == {}


def test_each_allowed_site_is_still_found_as_often() -> None:
    assert _site_counts() == {site: count for site, (count, _) in SITES.items()}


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


#: Ways to start a sending program that the first scan missed (review of #183-#188).
WRAPPED = [
    # A wrapper starts the program after its own options, which are not parsed.
    "subprocess.run(['timeout', '30', 'curl', u])",
    "subprocess.run(['timeout', '-s', 'KILL', '5', 'wget', u])",
    "subprocess.run(['sudo', 'curl', u])",
    "subprocess.run(['sudo', '-u', user, 'curl', u])",
    "subprocess.run(['timeout', t, 'curl', u])",
    "subprocess.run(['timeout', '5', 'env', '-S', 'curl -s', u])",
    "subprocess.run(['nohup', 'nice', '/usr/bin/gh', 'api', u])",
    "subprocess.run(['uv', 'run', 'gh', 'api', u])",
    "subprocess.run('timeout 5 curl ' + u, shell=True)",
    "subprocess.run(['Curl', u])",
    "subprocess.run([b'curl', u])",
    "subprocess.run(['x', u], executable='curl')",
    # A shell runs a script: each of its commands is judged.
    "subprocess.run(['bash', '-c', 'cd /tmp && curl x'])",
    "subprocess.run(['bash', '-c', 'sudo curl x'])",
    "subprocess.run(['sh', '-lc', 'if true; then curl x; fi'])",
    "subprocess.run('bash -c \"curl x\"', shell=True)",
    "subprocess.run('cd x; curl ' + u, shell=True)",
    "subprocess.run(f'{d} && curl {u}', shell=True)",
    "subprocess.run('echo $(gh api user)', shell=True)",
    "os.system('A=1 wget ' + u)",
    # A quoted argument is one word: its ``;`` ends nothing (review of #195).
    "subprocess.run('python -c \"pass; import socket\"', shell=True)",
    "subprocess.run('echo \"$(curl x)\"', shell=True)",
    "subprocess.run('echo \"ok\"; curl x', shell=True)",
    "subprocess.run('echo \"ok; curl x', shell=True)",
    # A comment ends at its line: the next line is a command (review of #195).
    "os.system('echo ok # comment\\ncurl x')",
    "os.system('# setup\\ngh api user')",
    # Shell text the lexer misread (review of #195): now any word that names one counts.
    "os.system('\"\"curl https://x')",
    "os.system('cd /tmp && env -Scurl https://example.com')",
    "os.system('env -iSwget x')",
    "os.system('env --split-string=curl x')",
    'os.system("# don\'t\\ncurl x")',
    "os.system('echo a # c;\\ncurl x')",
    "os.system('echo a # c)\\ncurl x')",
    "os.popen('true | curl ' + u)",
    "subprocess.getoutput('gh')",
    "subprocess.run('gh')",
    "asyncio.create_subprocess_shell('curl ' + u)",
    # os.spawn* and os.exec* take the command line as separate arguments.
    "os.spawnlp(os.P_WAIT, 'curl', 'curl', u)",
    "os.execl('/usr/bin/curl', 'curl', u)",
    "os.execlp('timeout', 'timeout', '5', 'curl', u)",
    "os.posix_spawnp('gh', ['x'], env)",
    "asyncio.create_subprocess_exec('wget', u)",
    "from os import execvp as e\ne('curl', ['curl', u])",
    # An argument held in a name keeps its place (review of #195).
    "os.execl('/usr/bin/env', 'env', '-u', var, 'curl')",
    "os.execl('/usr/bin/python3', 'python3', '-c', code_var, 'arg1')",
    # Code in a string is code.
    "exec('import socket')",
    "exec(\"subprocess.run(['curl', u])\")",
    "eval(compile('urlopen(u)', 'x', 'eval'))",
    "builtins.exec('import ssl')",
    "exec(code)",
    "exec(f'import {name}')",
    "exec('not python (')",
    "subprocess.run(['python3', '-c', 'import socket'])",
    "subprocess.run(['node', '-e', code])",
    # A spread is read in place, or else every word after it may start the program.
    "subprocess.run([*['curl'], u])",
    "subprocess.run([*('wget',), u])",
    "subprocess.run([*prefix, 'curl', u])",
    # Found since the council's review: no placeholder, a keyword, ``.exe``, this Python.
    "subprocess.run([f'curl', u])",
    "subprocess.run(['bash', '-c', f'curl'])",
    "subprocess.run(args='gh')",
    "subprocess.Popen(args='curl')",
    "subprocess.run(['curl.exe', u])",
    "subprocess.run(['C:/bin/gh.exe', 'api'])",
    "subprocess.run([sys.executable, '-c', 'import socket'])",
    # Modules that open a connection of their own kind.
    "import smtplib",
    "from xmlrpc.client import ServerProxy",
    "import webbrowser",
]
#: Look like the above, and start nothing that sends.
#: Shell scripts that start no sending program but name one: reported on purpose. A
#: script at a shell sink is not parsed, so any word in it that names a sending program
#: counts (fail closed). Three review rounds of lexer edge cases (quotes, comments,
#: operators glued to a new line) showed exact shell parsing misses real runs.
SINK_OVER_REPORTED = [
    "subprocess.run('echo \"ok; curl x\"', shell=True)",
    "os.system('echo \"\" curl x')",
    "os.system('echo \";\" curl x')",
    "os.system(\"echo '|' gh x\")",
    "os.system('echo a#b curl x')",
    "subprocess.run(\"printf '%s\\\\n' 'a | gh b'\", shell=True)",
]
NOT_WRAPPED = [
    "subprocess.run(['sudo', 'git', 'log'])",
    "subprocess.run(['timeout', '5', 'git', 'fetch'])",
    "subprocess.run(['bash', '-c', 'git log'])",
    "subprocess.run('git log | head', shell=True)",
    "os.execlp('git', 'git', 'log')",
    "os.execl('/usr/bin/python3', 'python3', '-c', 'pass', 'arg1')",
    "exec('x = 1')",
    "re.compile(r'curl')",
    "pattern.compile('not python (')",
    "subprocess.run([*parts, 'log'])",
    "subprocess.run([*['git', 'log'], 'gh'])",
    "x = ['command that prints nothing, add ; echo exit=$?']",
    '"""Run ``gh pr list`` and return its output; `curl` is never used."""',
    "def f() -> None:\n    '''Time the ``gh`` call; then `curl` nothing.'''",
    "m = 'the reviews caller (gemini, or gemini=SECRET_NAME) and pin it'",
    # Messages that name a program, and a call whose result is run (council review).
    'def f() -> None:\n    """gh pr list, read for one branch."""',
    "msg = 'Run `gh auth login` and try again'",
    "msg = 'time limit hit (curl the URL by hand)'",
    "log('watch out: curl is not used here')",
    "asyncio.run(main('gh'))",
    "subprocess.run([sys.executable, '-m', 'pytest'])",
    "subprocess.run(['bash', 'setup.sh', 'then gh'])",
]


def test_the_scan_sees_wrapped_and_hidden_programs(tmp_path: Path) -> None:
    found = {}
    for line in WRAPPED:
        (tmp_path / "m.py").write_text(line + "\n", encoding="utf-8")
        found[line] = bool(_opens(tmp_path / "m.py"))
    assert [line for line, seen in found.items() if not seen] == []


def test_a_shell_sink_over_reports_by_design(tmp_path: Path) -> None:
    found = {}
    for line in SINK_OVER_REPORTED:
        (tmp_path / "m.py").write_text(line + "\n", encoding="utf-8")
        found[line] = bool(_opens(tmp_path / "m.py"))
    assert [line for line, seen in found.items() if not seen] == []


def test_the_scan_finds_nothing_in_lookalikes(tmp_path: Path) -> None:
    found = {}
    for line in NOT_WRAPPED:
        (tmp_path / "m.py").write_text(line + "\n", encoding="utf-8")
        found[line] = _opens(tmp_path / "m.py")
    assert {line: seen for line, seen in found.items() if seen} == {}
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
