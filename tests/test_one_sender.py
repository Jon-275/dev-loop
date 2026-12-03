"""Only the GitHub client opens a connection (design: one GitHub client, invariant I2).

Every Python request that carries a GitHub token goes through
:func:`devloop.github_client.http`, which sends the token only to GitHub's API and
follows no redirect. So no other module under ``src/devloop`` may import a network
module or name a way to open a connection. The exemptions are named, with why, and
each must still need its exemption, so a stale one is noticed.

A sending program is seen however a command line starts it: directly, through ``env``,
a wrapper (``timeout``, ``sudo``) or a shell's script (``bash -c``, ``shell=True``,
``os.system``), as ``os.spawn*`` or ``os.exec*`` arguments, or after a spread
(``[*prefix, "curl"]``). Code in a string (``exec``, ``eval``, ``compile``,
``python -c``) is scanned as code, and code the scan cannot read is reported. A
wrapper's options are not parsed: every word after it may start the program, so
``sudo -u gh ls`` is reported too (fail closed).

Out of scope: a program or a module name held in a variable and started or imported
later (``tool = "curl"; run([tool, url])``), or built at run time (``"cu" + "rl"``, an
escape); only a name written where it is used is seen, and ``import_module`` with a
name it cannot read is reported as it is. Also out of scope: ``getattr(os, "system")``;
a choice between programs (``"curl" if a else "git"``); a program found or built by a
call (``shutil.which("curl")``, ``Path("/usr/bin/curl")``); ``git``, ``ssh`` and other
programs that connect but are not ``gh``, ``curl`` or ``wget``; files that are not
Python (templates, scripts); and modules outside ``src/devloop``.
"""

from __future__ import annotations

import ast
import functools
import posixpath
import re
import shlex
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
#: Words that come before a command in a shell script, or are not one.
SHELL_KEYWORDS = frozenset("if then else elif fi do done while until ! case esac function".split())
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
    return _scan(path.read_text(encoding="utf-8"))


def _scan(source: str) -> list[str]:
    """Return what Python ``source`` imports or runs that connects; unreadable code too."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ["code that does not parse"]
    found: list[str] = []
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
            if re.search(r"[\s;&|`]|\$\(", text):
                found += _script(text)  # a command line in one string, for a shell
    return found


def _network(module: str) -> bool:
    """Return whether ``module`` is a network module or one of its submodules."""
    return any(module == m or module.startswith(f"{m}.") for m in NETWORK_MODULES)


def _text(node: ast.AST) -> str | None:
    """Return the text of a string or bytes literal, or ``None`` for anything else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        value = node.value
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    return None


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
        found += _starts(tuple(t for a in call.args if (t := _text(a)) is not None))
    shell = any(
        k.arg == "shell" and not (isinstance(k.value, ast.Constant) and not k.value.value)
        for k in call.keywords
    )
    first = call.args[0] if call.args else None
    if first is not None and (
        name in SHELL_SINKS
        or shell
        or (name in RUNNERS and not isinstance(first, (ast.List, ast.Tuple)))
    ):
        found += [one for n in ast.walk(first) if (t := _text(n)) is not None for one in _script(t)]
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
        else:
            words.append(_text(element))
    return tuple(words)


@functools.cache
def _starts(words: tuple[str | None, ...]) -> list[str]:
    """Return the sending program a command line starts: ``gh``, ``/usr/bin/curl``.

    The program is the first word's last part, in any case. After ``env``, its options
    and ``NAME=value`` settings are passed over to the program it starts
    (:func:`_after_env`). After a wrapper, a shell or a spread, every later word may
    start the program, and a shell's words may be scripts. ``python -c`` code is scanned;
    other code on a command line is reported, as it cannot be read. A first word that is
    not written out (a variable) is out of reach.
    """
    if not words or words[0] is None:
        return []
    if words[0] == SPREAD:
        return _anywhere(words[1:])
    program = posixpath.basename(words[0]).lower()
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
        return _anywhere(rest) + [one for w in rest if w for one in _script(w)]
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
    """Return what a shell script starts: each of its commands, judged as a command line.

    A command begins after ``;``, ``&``, ``|``, a bracket, a backtick, ``$(`` or a new
    line, and after the ``NAME=value`` settings and keywords (``if``, ``then``) in front.
    """
    found: list[str] = []
    for piece in re.split(r"\$\(|[;&|(){}`\n]", text):
        try:
            words = shlex.split(piece)
        except ValueError:  # an open quote: the script is cut there
            words = piece.replace('"', " ").replace("'", " ").split()
        while words and (
            words[0] in SHELL_KEYWORDS or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0])
        ):
            words = words[1:]
        found += _starts(tuple(words))
    return found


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
    "cmd = 'cd x; curl ' + u",
    "subprocess.run('echo $(gh api user)', shell=True)",
    "os.system('A=1 wget ' + u)",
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
    # Modules that open a connection of their own kind.
    "import smtplib",
    "from xmlrpc.client import ServerProxy",
    "import webbrowser",
]
#: Look like the above, and start nothing that sends.
NOT_WRAPPED = [
    "subprocess.run(['sudo', 'git', 'log'])",
    "subprocess.run(['timeout', '5', 'git', 'fetch'])",
    "subprocess.run(['bash', '-c', 'git log'])",
    "subprocess.run('git log | head', shell=True)",
    "os.execlp('git', 'git', 'log')",
    "exec('x = 1')",
    "re.compile(r'curl')",
    "pattern.compile('not python (')",
    "subprocess.run([*parts, 'log'])",
    "subprocess.run([*['git', 'log'], 'gh'])",
    "x = ['command that prints nothing, add ; echo exit=$?']",
    '"""Run ``gh pr list`` and return its output; `curl` is never used."""',
    "def f() -> None:\n    '''Time the ``gh`` call; then `curl` nothing.'''",
    "m = 'the reviews caller (gemini, or gemini=SECRET_NAME) and pin it'",
]


def test_the_scan_sees_wrapped_and_hidden_programs(tmp_path: Path) -> None:
    found = {}
    for line in WRAPPED:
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
