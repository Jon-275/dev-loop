"""Tests for the hook's shell splitter: what it splits, and every form it refuses."""

import pytest

from devloop.hook.shell import Refused, Simple, parse


def _split(text: str) -> list[tuple[list[str], list[tuple[str, str]], str]]:
    """Return each simple command of ``text`` as (words, redirections, separator)."""
    return [(s.words, s.redirects, sep) for s, sep in parse(text)]


SPLITS = [
    ("git status", [(["git", "status"], [], "end")]),
    ("git status;rm x", [(["git", "status"], [], ";"), (["rm", "x"], [], "end")]),
    ("a&b", [(["a"], [], "&"), (["b"], [], "end")]),
    ("a&&b", [(["a"], [], "&&"), (["b"], [], "end")]),
    ("a||b", [(["a"], [], "||"), (["b"], [], "end")]),
    ("a|b", [(["a"], [], "|"), (["b"], [], "end")]),
    ("a|&b", [(["a"], [], "|&"), (["b"], [], "end")]),
    ("a\nb", [(["a"], [], "\n"), (["b"], [], "end")]),
    ("a\n\nb\n", [(["a"], [], "\n"), (["b"], [], "\n")]),
    ("a;", [(["a"], [], ";")]),
    ("a \\\n -s", [(["a", "-s"], [], "end")]),
    ('"g"it \'st\'"atus"', [(["git", "status"], [], "end")]),
    ("g\\it a\\;b", [(["git", "a;b"], [], "end")]),
    ('echo "a\\"b\\\\c\\d"', [(["echo", 'a"b\\c\\d'], [], "end")]),
    ("echo 'a $b `c`'", [(["echo", "a $b `c`"], [], "end")]),
    ("echo '' x", [(["echo", "", "x"], [], "end")]),
    ("a 2>&1", [(["a"], [(">&", "1")], "end")]),
    ("a 2>/dev/null", [(["a"], [(">", "/dev/null")], "end")]),
    ("a>b c", [(["a", "c"], [(">", "b")], "end")]),
    ("a >> b", [(["a"], [(">>", "b")], "end")]),
    ("a &> b", [(["a"], [("&>", "b")], "end")]),
    ("a &>> b", [(["a"], [("&>>", "b")], "end")]),
    ("a >| b", [(["a"], [(">|", "b")], "end")]),
    ("a 1<> b", [(["a"], [("<>", "b")], "end")]),
    ("a < b", [(["a"], [("<", "b")], "end")]),
    ("a 2>&-", [(["a"], [(">&", "-")], "end")]),
    ('a "2">b', [(["a", "2"], [(">", "b")], "end")]),  # a quoted 2 is a word
    ("> b", [([], [(">", "b")], "end")]),
    ("a --x=y HEAD^ a,b", [(["a", "--x=y", "HEAD^", "a,b"], [], "end")]),
]


@pytest.mark.parametrize(("text", "expected"), SPLITS)
def test_text_is_split_as_the_shell_splits_it(
    text: str, expected: list[tuple[list[str], list[tuple[str, str]], str]]
) -> None:
    assert _split(text) == expected


REFUSED = [
    # Characters that could be read one way here and another by the shell.
    ("a\r", "character"),
    ("a\x00", "character"),
    ("a\x1b[0m", "character"),
    ("a\x0bb", "character"),
    ("a ;rm x", "character"),
    ("a rm x", "character"),
    ("a; rm x", "character"),  # Greek question mark, looks like ;
    # Expansions and substitutions.
    ("a $(id)", "expansion"),
    ("a `id`", "substitution"),
    ('a "$HOME"', "inside double quotes"),
    ('a "`id`"', "inside double quotes"),
    ("a $'\\x3b'", "expansion"),
    ("a ${x}", "expansion"),
    ("a $x", "expansion"),
    ("a <(id)", "process substitution"),
    ("a >(id)", "redirection >("),
    ("a <<EOF\nx\nEOF", "git commit -F <file>"),
    ("a <<< x", "here-string"),
    # Globs, tilde, groups, comments, history, zsh forms.
    ("a src/*", "glob"),
    ("a > b[l]", "glob"),
    ("a > b?", "glob"),
    ("a ]", "glob"),
    ("a > ~/x", "home-folder"),
    ("a {fd}>x", "brace"),
    ("(a)", "subshell"),
    ("{ a; }", "brace"),
    ("a # x", "starting with '#'"),
    ("=a", "starting with '='"),
    ("! a", "history"),
    ("a >! b", "redirection >!"),
    ("a >>! b", "redirection >>!"),
    ("a &| b", "zsh operator"),
    ("a &! ", "zsh operator"),
    # Text that is not whole.
    ("a 'b", "unterminated"),
    ('a "b', "unterminated"),
    ("a \\", "backslash at the end"),
    ("a >", "no target"),
    ("a > > b", "no target"),
    ("a > ;", "no target"),
    ("a &> > b", "no target"),
    ("a > ''", "empty file name"),
    # Empty commands.
    ("", "empty command"),
    ("   ", "empty command"),
    ("; a", "empty command"),
    ("a && && b", "empty command"),
    ("a | | b", "empty command"),
    ("a ;; b", "empty command"),
]


@pytest.mark.parametrize(("text", "reason"), REFUSED)
def test_forms_outside_the_subset_are_refused_with_a_reason(text: str, reason: str) -> None:
    with pytest.raises(Refused) as caught:
        parse(text)
    assert reason in str(caught.value), str(caught.value)


def test_a_simple_command_knows_when_it_is_empty() -> None:
    assert Simple().empty()
    assert not Simple(redirects=[(">", "x")]).empty()
