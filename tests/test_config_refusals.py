"""What devloop.toml refuses, in which words, and which fault a file with two reports.

These pin ``devloop.config`` as it is: each refusal with its exact text, and the order of
the checks. A changed message or order is a change adopters see, so it is made here on
purpose, never by accident.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from devloop.config import ConfigError, load_config, parse_config

BASE = '[framework]\nversion = "0.1"\n'

SECTIONS = (
    "framework",
    "pr",
    "tiers",
    "review",
    "labels",
    "lessons",
    "agents",
    "skills",
    "council",
    "changelog",
    "docs",
    "gate",
    "github",
    "run",
)


@pytest.mark.parametrize("section", SECTIONS)
def test_a_section_that_is_not_a_table_is_refused(section: str) -> None:
    text = f"{section} = 1\n" + ("" if section == "framework" else BASE)
    with pytest.raises(ConfigError) as refused:
        parse_config(text)
    assert str(refused.value) == f"[{section}] must be a table"


@pytest.mark.parametrize("section", [name for name in SECTIONS if name != "tiers"])
def test_a_key_the_section_does_not_have_is_refused(section: str) -> None:
    """A misspelt key never falls back to a default without a word."""
    text = BASE + "bogus = 1\n" if section == "framework" else BASE + f"[{section}]\nbogus = 1\n"
    with pytest.raises(ConfigError) as refused:
        parse_config(text)
    assert str(refused.value) == f"unknown key {section}.bogus in devloop.toml"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[nope]\n", "unknown section [nope] in devloop.toml"),
        ("[framework]\n", "framework.version is required"),
        ('[framework]\nversion = ""\n', "framework.version must be a non-empty string"),
        ("[framework]\nversion = 0.13\n", "framework.version must be a non-empty string"),
    ],
)
def test_a_file_without_a_usable_version_is_refused(text: str, message: str) -> None:
    with pytest.raises(ConfigError) as refused:
        parse_config(text)
    assert str(refused.value) == message


def test_a_file_that_is_not_toml_is_refused_with_the_parser_s_reason() -> None:
    """Only the start is pinned: the rest is the TOML parser's own sentence."""
    with pytest.raises(ConfigError, match=r"^devloop\.toml is not valid TOML: \S"):
        parse_config("not = [toml")


def test_a_missing_file_is_refused_with_its_path(tmp_path: Path) -> None:
    path = tmp_path / "devloop.toml"
    with pytest.raises(ConfigError) as refused:
        load_config(path)
    assert str(refused.value) == f"{path} not found: run `devloop init`"


#: Endings many refusals share.
STRINGS = " must be a list of non-empty strings"
FOLDER = " must start with a folder's own name, such as 'tests/*'"
INSIDE = " must be a relative path inside the project"
TEXT = " must be a non-empty string"
COUNT = " must be an integer of zero or more"
POSITIVE = " must be a positive integer"
POSTED = " is a status another devloop job posts"
METHODS = (
    "github.merge_methods must be a list of ('merge', 'squash', 'rebase'), each once, or \"skip\""
)
APPROVAL = (
    "github.fork_pr_approval must be one of ('first_time_contributors_new_to_github', "
    "'first_time_contributors', 'all_external_contributors') or \"skip\""
)
TOOLS_KNOWN = "['antigravity', 'claude', 'codex', 'copilot', 'cursor', 'gemini']"

#: Each value a section refuses, as the lines after ``BASE``, with the exact refusal.
REFUSED = [
    ("[pr]\nmax_lines = 0", "pr.max_lines" + POSITIVE),
    ('[pr]\nmax_lines = "800"', "pr.max_lines" + POSITIVE),
    ("[pr]\nmax_lines = true", "pr.max_lines" + POSITIVE),
    ('[pr]\nexclude = "uv.lock"', "pr.exclude" + STRINGS),
    ('[pr]\nexclude = [""]', "pr.exclude" + STRINGS),
    ('[pr]\ntest_paths = "tests/*"', "pr.test_paths" + STRINGS),
    (
        '[pr]\ntest_paths = ["/abs/*"]',
        "pr.test_paths: '/abs/*' must be a relative path inside the project",
    ),
    (
        '[pr]\ntest_paths = ["../x/*"]',
        "pr.test_paths: '../x/*' must be a relative path inside the project",
    ),
    ('[pr]\ntest_paths = ["*"]', "pr.test_paths: '*'" + FOLDER),
    ('[pr]\ntest_paths = ["**/"]', "pr.test_paths: '**/'" + FOLDER),
    ('[pr]\ntest_paths = ["*.py"]', "pr.test_paths: '*.py'" + FOLDER),
    ('[pr]\ntest_paths = ["?*/x"]', "pr.test_paths: '?*/x'" + FOLDER),
    ('[pr]\ntest_paths = ["[!.]*/x"]', "pr.test_paths: '[!.]*/x'" + FOLDER),
    ('[pr]\ntest_paths = ["tests"]', "pr.test_paths: 'tests'" + FOLDER),
    ('[pr]\ntest_paths = ["./*"]', "pr.test_paths: './*'" + FOLDER),
    ('[pr]\ntest_paths = ["./"]', "pr.test_paths: './'" + FOLDER),
    (
        '[pr]\nexclude_blocks = "x"',
        "pr.exclude_blocks must be a list of { path, start, end } tables",
    ),
    (
        '[pr]\nexclude_blocks = [{ path = "a" }]',
        "pr.exclude_blocks[0] must have exactly path, start and end",
    ),
    (
        '[pr]\nexclude_blocks = [{ path = "a", start = "", end = "e" }]',
        "pr.exclude_blocks[0].start" + TEXT,
    ),
    (
        '[pr]\nexclude_blocks = [{ path = "../a", start = "s", end = "e" }]',
        "pr.exclude_blocks[0].path: '../a'" + INSIDE,
    ),
    ('[pr]\nlarge_label = ""', "pr.large_label" + TEXT),
    ('[tiers]\n4 = ["x"]', "tiers: tier keys are 1, 2 or 3, not '4'"),
    ('[tiers]\none = ["x"]', "tiers: tier keys are 1, 2 or 3, not 'one'"),
    ('[tiers]\n1 = "x"', "tiers.1" + STRINGS),
    ('[tiers]\n2 = ["x"]', "tier 2 is the default for unmatched files; list only tiers 1 and 3"),
    ("[review]\nproviders = 1", "review.providers must be a table of tier = value"),
    ('[review]\nproviders = { 9 = ["a"] }', "review.providers: tier keys are 1, 2 or 3, not '9'"),
    ('[review]\nproviders = { 1 = "a" }', "review.providers.1" + STRINGS),
    ('[review]\nblocking_severities = "P1"', "review.blocking_severities" + STRINGS),
    (
        '[review]\nblocking_severities = ["P9"]',
        "review.blocking_severities: 'P9' is not one of ('P0', 'P1', 'P2', 'P3')",
    ),
    ('[review]\nlenses_dir = ""', "review.lenses_dir" + TEXT),
    ('[review]\nlenses_dir = "/abs"', "review.lenses_dir: '/abs'" + INSIDE),
    ('[review]\nlenses_dir = "a\\\\b"', "review.lenses_dir: 'a\\\\b'" + INSIDE),
    ("[review]\nfiles = []", "review.files must name at least one pattern"),
    ('[review]\nfiles = "*.py"', "review.files" + STRINGS),
    ('[review]\nhigh_effort = "*"', "review.high_effort" + STRINGS),
    ('[review]\nfeedback = ""', "review.feedback" + TEXT),
    ('[review]\nfeedback = "../x.json"', "review.feedback: '../x.json'" + INSIDE),
    ("[review]\nlessons = 1", "review.lessons" + TEXT),
    ('[review]\nlessons = "../x.json"', "review.lessons: '../x.json'" + INSIDE),
    ('[review]\nsecret_scan = "yes"', "review.secret_scan must be true or false"),
    ('[review]\nsecret_allow = "x"', "review.secret_allow" + STRINGS),
    ("[review]\noutside_max_chars = -1", "review.outside_max_chars" + COUNT),
    ("[review]\noutside_max_chars = true", "review.outside_max_chars" + COUNT),
    ("[review]\nmax_rounds = -1", "review.max_rounds" + COUNT),
    ("[review]\nreviewers = 1", "[reviewers] must be a table"),
    ("[review]\nreviewers = { x = 1 }", "[review.reviewers.x] must be a table"),
    (
        '[review.reviewers.Bad]\nkind = "openai"',
        "review.reviewers.Bad: a reviewer name is a lower-case word",
    ),
    (
        '[review.reviewers.x]\nkind = "openai"\ncolour = 1',
        "unknown key review.reviewers.x.colour in devloop.toml",
    ),
    (
        '[review.reviewers.x]\nmodel = "m"',
        "review.reviewers.x.kind must be one of ('gemini', 'openai', 'anthropic')",
    ),
    ('[review.reviewers.x]\nkind = ""', "review.reviewers.x.kind" + TEXT),
    (
        '[review.reviewers.x]\nkind = "llama"',
        "review.reviewers.x.kind must be one of ('gemini', 'openai', 'anthropic')",
    ),
    ('[review.reviewers.x]\nkind = "openai"\nmodel = ""', "review.reviewers.x.model" + TEXT),
    ('[review.reviewers.x]\nkind = "openai"\nbase_url = ""', "review.reviewers.x.base_url" + TEXT),
    (
        '[review.reviewers.x]\nkind = "openai"\nbase_url = "http://a"',
        "review.reviewers.x.base_url must be an https:// URL",
    ),
    ('[review.reviewers.x]\nkind = "openai"\nkey = ""', "review.reviewers.x.key" + TEXT),
    (
        '[review.reviewers.x]\nkind = "openai"\nkey = "lower"',
        "review.reviewers.x.key must name an environment variable (A_KEY)",
    ),
    (
        '[review.reviewers.x]\nkind = "openai"\ndimensions = 1',
        "review.reviewers.x.dimensions must be a table of TAG = name",
    ),
    (
        '[review.reviewers.x]\nkind = "openai"\ndimensions = { D1 = "" }',
        "review.reviewers.x.dimensions must be a table of TAG = name",
    ),
    (
        '[review.reviewers.x]\nkind = "openai"\ndimensions = { "D-1" = "a" }',
        "review.reviewers.x.dimensions must be a table of TAG = name",
    ),
    ('[review.reviewers.x]\nkind = "openai"\nsummary = ""', "review.reviewers.x.summary" + TEXT),
    ('[labels]\nprefixes = "ok"', "labels.prefixes" + STRINGS),
    ('[labels]\nprefixes = ["ok:"]', "labels.prefixes: 'ok:' must be a lower-case word, no colon"),
    ('[labels]\nwait_for = "x"', "labels.wait_for" + STRINGS),
    ("[labels]\nwait_for_checks = [1]", "labels.wait_for_checks" + STRINGS),
    ('[lessons]\nrepo = "x"', "lessons.repo must be owner/name"),
    ("[lessons]\nrepo = 1", "lessons.repo must be owner/name"),
    ('[lessons]\nseed = ""', "lessons.seed" + TEXT),
    ('[lessons]\nseed = "../s.json"', "lessons.seed: '../s.json'" + INSIDE),
    ('[lessons]\ndoc = "/abs.md"', "lessons.doc: '/abs.md'" + INSIDE),
    ('[lessons]\nagents = "../AGENTS.md"', "lessons.agents: '../AGENTS.md'" + INSIDE),
    ('[agents]\ntools = "claude"', "agents.tools" + STRINGS),
    ('[agents]\ntools = ["vim"]', "agents.tools: unknown tool 'vim'; known: " + TOOLS_KNOWN),
    ('[agents]\ntools = ["claude", "claude"]', "agents.tools: a tool is listed twice"),
    ("[agents]\nskills_targets = []", "agents.skills_targets must name at least one folder"),
    ('[agents]\nskills_targets = "x"', "agents.skills_targets" + STRINGS),
    ('[agents]\nskills_targets = ["../x"]', "agents.skills_targets: '../x'" + INSIDE),
    ('[agents]\nskills_targets = ["/abs"]', "agents.skills_targets: '/abs'" + INSIDE),
    ('[agents]\ncommit_attribution = "yes"', "agents.commit_attribution must be true or false"),
    ('[skills]\ninclude = "x"', "skills.include" + STRINGS),
    ('[skills]\nproject = ""', "skills.project" + TEXT),
    ('[skills]\nproject = "../skills"', "skills.project: '../skills'" + INSIDE),
    ('[council]\nroles_dir = ""', "council.roles_dir" + TEXT),
    ('[council]\nroles_dir = "../roles"', "council.roles_dir: '../roles'" + INSIDE),
    ("[council]\nmax_reviewers = 5", "council.max_reviewers must be a table of tier = value"),
    (
        "[council]\nmax_reviewers = { 7 = 1 }",
        "council.max_reviewers: tier keys are 1, 2 or 3, not '7'",
    ),
    ("[council]\nmax_reviewers = { 1 = -1 }", "council.max_reviewers.1" + COUNT),
    ("[council]\nmax_reviewers = { 1 = true }", "council.max_reviewers.1" + COUNT),
    (
        "[council]\nrequire_status = [7]",
        "council.require_status must be a list of tiers (1, 2 or 3)",
    ),
    (
        "[council]\nrequire_status = [true]",
        "council.require_status must be a list of tiers (1, 2 or 3)",
    ),
    ("[council]\nrequire_status = 1", "council.require_status must be a list of tiers (1, 2 or 3)"),
    ('[council]\ndeclined = "x"', "council.declined" + STRINGS),
    ("[changelog]\nsections = {}", "changelog.sections must be a table of name = heading"),
    ("[changelog]\nsections = 1", "changelog.sections must be a table of name = heading"),
    (
        '[changelog]\nsections = { Added = "Added" }',
        "changelog.sections.Added: a lower-case name and a heading",
    ),
    (
        '[changelog]\nsections = { added = "" }',
        "changelog.sections.added: a lower-case name and a heading",
    ),
    ('[changelog]\ndir = ""', "changelog.dir" + TEXT),
    ('[changelog]\ndir = "../x"', "changelog.dir: '../x'" + INSIDE),
    ('[changelog]\nfile = "/abs.md"', "changelog.file: '/abs.md'" + INSIDE),
    ('[changelog]\ncode = "src/*"', "changelog.code" + STRINGS),
    ('[docs]\nfiles = "*.md"', "docs.files" + STRINGS),
    ('[docs]\ntests = [""]', "docs.tests" + STRINGS),
    ('[gate]\ncontext = ""', "gate.context" + TEXT),
    (
        '[gate]\ncontext = "' + "x" * 101 + '"',
        "gate.context must be one line of at most 100 characters",
    ),
    (
        "[gate]\nstatuses = []",
        "gate.statuses and gate.checks are both empty: the strict lane needs one",
    ),
    ('[gate]\nstatuses = "x"', "gate.statuses" + STRINGS),
    (
        '[gate]\nstatuses = ["a", "a"]',
        "gate.statuses and gate.checks name a status or a check twice",
    ),
    (
        '[gate]\nchecks = [{ name = "Review labels", app = 1 }]',
        "gate.statuses and gate.checks name a status or a check twice",
    ),
    (
        '[gate]\nstatuses = ["Merge gate"]',
        "gate.context 'Merge gate': the gate cannot wait for its own status",
    ),
    (
        '[gate]\nlight_blocks = ["Merge gate"]',
        "gate.context 'Merge gate': the gate cannot wait for its own status",
    ),
    ('[gate]\ncontext = "review labels"', "gate.context 'review labels'" + POSTED),
    ('[gate]\ncontext = "Council review"', "gate.context 'Council review'" + POSTED),
    ('[gate]\ncontext = "Base check"', "gate.context 'Base check'" + POSTED),
    ('[gate]\ncontext = "GEMINI review"', "gate.context 'GEMINI review'" + POSTED),
    (
        '[gate]\ncontext = "X review"\n[review.reviewers.x]\nkind = "openai"',
        "gate.context 'X review'" + POSTED,
    ),
    (
        '[gate]\ncontext = "Alpha review"\nstatuses = ["s"]\n[labels]\nwait_for = ["Alpha review"]',
        "gate.context 'Alpha review'" + POSTED,
    ),
    ('[gate]\nlight = ["/abs"]', "gate.light: '/abs'" + INSIDE),
    ('[gate]\nlight = ["a/../b"]', "gate.light: 'a/../b'" + INSIDE),
    ('[gate]\ncontrol = ["a\\\\b"]', "gate.control: 'a\\\\b'" + INSIDE),
    ('[gate]\nlight = "x"', "gate.light" + STRINGS),
    ('[gate]\nchecks = "x"', "gate.checks must be a list of { name, app } tables"),
    (
        '[gate]\nchecks = [{ name = "a" }]',
        "gate.checks[0] must have exactly name and app, or name, app, workflow and title",
    ),
    ('[gate]\nchecks = [{ name = "", app = 1 }]', "gate.checks[0].name" + TEXT),
    ('[gate]\nchecks = [{ name = "a", app = 0 }]', "gate.checks[0].app" + POSITIVE),
    ('[gate]\nchecks = [{ name = "a", app = true }]', "gate.checks[0].app" + POSITIVE),
    ('[gate]\nlight_blocks = "x"', "gate.light_blocks" + STRINGS),
    ('[gate]\ntrusted_bots = "x"', "gate.trusted_bots" + STRINGS),
    ("[gate]\nmax_light_files = 0", "gate.max_light_files" + POSITIVE),
    ('[github]\nenforce_admins = "no"', 'github.enforce_admins must be true, false or "skip"'),
    ('[github]\nrequired_checks = ["a", "a"]', "github.required_checks names a check twice"),
    ('[github]\nrequired_checks = "all"', "github.required_checks" + STRINGS),
    (
        '[github]\ncode_owner_review = "maybe"',
        'github.code_owner_review must be true, false, "advice" or "skip"',
    ),
    ('[github]\nfork_pr_approval = "nobody"', APPROVAL),
    ("[github]\nfork_pr_approval = true", APPROVAL),
    ("[github]\nmerge_methods = []", METHODS),
    ('[github]\nmerge_methods = ["fast"]', METHODS),
    ('[github]\nmerge_methods = ["merge", "merge"]', METHODS),
    ('[github]\nmerge_methods = "merge"', METHODS),
    ("[run]\nsessions = 0", "run.sessions" + POSITIVE),
    ("[run]\ntokens = -1", "run.tokens" + POSITIVE),
    ("[run]\nno_progress = true", "run.no_progress" + POSITIVE),
    ("[run]\nidle_minutes = 60", "run.idle_minutes must be less than run.session_minutes"),
    (
        "[run]\npoll_seconds = 7200",
        "run.poll_seconds must not be longer than run.review_wait_minutes, in seconds "
        "(7200 > 60 × 60 = 3600)",
    ),
    (
        "[run]\nmerge_tiers = [1, 2]",
        'run.merge_tiers names tier 1, but run.tier1 is "pr": a tier-1 change waits for the '
        'owner; set run.tier1 = "merge" to let the loop merge it (decision 0024)',
    ),
    ("[run]\nmerge_tiers = [2, 2]", "run.merge_tiers may name 1, 2 and 3, each once"),
    ("[run]\nmerge_tiers = [4]", "run.merge_tiers may name 1, 2 and 3, each once"),
    (
        '[run]\ntier1 = "hold"\nmerge_tiers = [1]',
        'run.merge_tiers names tier 1, but run.tier1 is "hold": a tier-1 change waits for the '
        'owner; set run.tier1 = "merge" to let the loop merge it (decision 0024)',
    ),
    (
        '[run]\ntier1 = "merge"\nmerge_tiers = [2, 3]',
        'run.tier1 is "merge", but run.merge_tiers does not name tier 1',
    ),
    ("[run]\nconfirm_tiers = [0]", "run.confirm_tiers may name 1, 2 and 3, each once"),
    ("[run]\nconfirm_tiers = [3, 3]", "run.confirm_tiers may name 1, 2 and 3, each once"),
    ('[run]\nconfirm_tiers = "all"', "run.confirm_tiers must be a list of tiers"),
    ("[run]\nmerge_tiers = [true]", "run.merge_tiers must be a list of tiers"),
    ('[run]\ngates = [""]', "run.gates" + STRINGS),
    ("[run]\nallowed_tools = []", "run.allowed_tools must name at least one tool"),
    ('[run]\nbase = "-x"', "run.base '-x' is not a branch name devloop accepts"),
    ('[run]\ntool = "codex"', "run.tool 'codex' is not one of claude"),
    ('[run]\ntier1 = "always"', "run.tier1 'always' is not one of pr, hold, merge"),
    ('[run]\ntier1 = "PR"', "run.tier1 'PR' is not one of pr, hold, merge"),
    ("[run]\ntier1 = true", "run.tier1 must be a non-empty string"),
    ('[run]\ntier1 = ""', "run.tier1 must be a non-empty string"),
    ('[run]\nbase = "a..b"', "run.base 'a..b' is not a branch name devloop accepts"),
    ('[run]\nbase = "main.lock"', "run.base 'main.lock' is not a branch name devloop accepts"),
    ('[run]\nbase = "main/"', "run.base 'main/' is not a branch name devloop accepts"),
    ('[run]\nbase = "feature//x"', "run.base 'feature//x' is not a branch name devloop accepts"),
    ('[run]\nbase = "a.lock/b"', "run.base 'a.lock/b' is not a branch name devloop accepts"),
    ('[run]\nbase = "a/.b"', "run.base 'a/.b' is not a branch name devloop accepts"),
    ('[run]\nbase = "a."', "run.base 'a.' is not a branch name devloop accepts"),
    ('[run]\nbase = "HEAD"', "run.base 'HEAD' is not a branch name devloop accepts"),
]


@pytest.mark.parametrize(("body", "message"), REFUSED)
def test_a_refused_value_is_named_in_these_words(body: str, message: str) -> None:
    with pytest.raises(ConfigError) as refused:
        parse_config(BASE + body + "\n")
    assert str(refused.value) == message


def test_every_section_has_a_refused_value() -> None:
    """The table above covers each section that has a value to refuse."""
    named = {body.split("]")[0].lstrip("[").split(".")[0] for body, _ in REFUSED}
    assert named == set(SECTIONS) - {"framework"}


#: Files with two faults, and the one that is reported: the order of the checks.
FIRST_FAULT = [
    # An unknown section is found before anything else, in the file's own order.
    ("[zzz]\n[aaa]\n", "unknown section [zzz] in devloop.toml"),
    ("[aaa]\n" + BASE + "[pr]\nbogus = 1\n", "unknown section [aaa] in devloop.toml"),
    # Then the keys of the first ten sections, and the missing version among them.
    (BASE + "[pr]\nmax_lines = 0\n[docs]\nbogus = 1\n", "unknown key docs.bogus in devloop.toml"),
    ("[pr]\nbogus = 1\n", "framework.version is required"),
    # Then the changelog's values, the reviewers and labels.wait_for, in that order.
    (
        "[framework]\nversion = 1\n[changelog]\nsections = {}\n",
        "changelog.sections must be a table of name = heading",
    ),
    (
        BASE + '[changelog]\ndir = "../x"\n[review.reviewers.x]\nmodel = "m"\n',
        "changelog.dir: '../x' must be a relative path inside the project",
    ),
    (
        BASE + '[pr]\nmax_lines = 0\n[review.reviewers.x]\nmodel = "m"\n',
        "review.reviewers.x.kind must be one of ('gemini', 'openai', 'anthropic')",
    ),
    (
        BASE + '[pr]\nmax_lines = 0\n[labels]\nwait_for = "x"\n',
        "labels.wait_for must be a list of non-empty strings",
    ),
    # Then each section in turn; [tiers], [gate] and [github] are first opened here.
    (
        BASE + '[pr]\nmax_lines = 0\n[labels]\nprefixes = "x"\n',
        "pr.max_lines must be a positive integer",
    ),
    (BASE + '[pr]\nmax_lines = 0\n[tiers]\n2 = ["x"]\n', "pr.max_lines must be a positive integer"),
    (
        BASE + '[tiers]\n2 = ["x"]\n[review]\nfiles = []\n',
        "tier 2 is the default for unmatched files; list only tiers 1 and 3",
    ),
    (
        BASE + '[review]\nfiles = []\n[labels]\nprefixes = ["ok:"]\n',
        "review.files must name at least one pattern",
    ),
    (
        BASE + '[labels]\nprefixes = ["ok:"]\n[lessons]\nrepo = "x"\n',
        "labels.prefixes: 'ok:' must be a lower-case word, no colon",
    ),
    (
        BASE + '[lessons]\nrepo = "x"\n[agents]\ncommit_attribution = 1\n',
        "lessons.repo must be owner/name",
    ),
    (
        BASE + '[agents]\ncommit_attribution = 1\n[skills]\nproject = ""\n',
        "agents.commit_attribution must be true or false",
    ),
    (
        BASE + '[skills]\nproject = ""\n[council]\nroles_dir = ""\n',
        "skills.project must be a non-empty string",
    ),
    (
        BASE + '[council]\nroles_dir = ""\n[docs]\nfiles = "x"\n',
        "council.roles_dir must be a non-empty string",
    ),
    (
        BASE + '[docs]\nfiles = "x"\n[gate]\nbogus = 1\n',
        "docs.files must be a list of non-empty strings",
    ),
    (BASE + "[pr]\nmax_lines = 0\n[gate]\nbogus = 1\n", "pr.max_lines must be a positive integer"),
    (
        BASE + '[gate]\ncontext = ""\n[github]\nbogus = 1\n',
        "gate.context must be a non-empty string",
    ),
    # Inside a section.
    (BASE + '[lessons]\nrepo = "x"\nseed = ""\n', "lessons.repo must be owner/name"),
    (
        BASE + '[github]\nrequired_checks = ["a", "a"]\nenforce_admins = "no"\n',
        'github.enforce_admins must be true, false or "skip"',
    ),
    (
        BASE + '[gate]\nstatuses = ["Merge gate"]\nlight = ["/abs"]\n',
        "gate.context 'Merge gate': the gate cannot wait for its own status",
    ),
]


@pytest.mark.parametrize(("text", "message"), FIRST_FAULT)
def test_a_file_with_two_faults_reports_the_same_one(text: str, message: str) -> None:
    with pytest.raises(ConfigError) as refused:
        parse_config(text)
    assert str(refused.value) == message


def test_a_poll_as_long_as_the_review_wait_loads_and_one_second_more_is_refused() -> None:
    wait = "[run]\nreview_wait_minutes = 2\npoll_seconds = "
    assert parse_config(BASE + wait + "120\n").run.poll_seconds == 120
    with pytest.raises(ConfigError, match=r"\(121 > 2 × 60 = 120\)$"):
        parse_config(BASE + wait + "121\n")
