"""The step every workflow uses to install devloop: built only with tools fixed by hash.

A reusable workflow called from another repository has no checkout of dev-loop, so it
cannot read ``build-constraints.txt``. Each install step writes its own copy of the
file to ``$RUNNER_TEMP`` and builds under it. The committed file is the only source:
the text is pinned here from it, and tests/test_build_constraints.py checks that every
step carries exactly this text.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: The build tools and their hashes, as committed.
PIN = (ROOT / "build-constraints.txt").read_text(encoding="utf-8")
#: Write the copy where no checkout can replace it, and name it.
WRITE = (
    'constraints="$RUNNER_TEMP/devloop-build-constraints.txt"\n'
    "cat > \"$constraints\" <<'CONSTRAINTS'\n"
    f"{PIN}"
    "CONSTRAINTS\n"
)
#: What every uv command that builds devloop is given: the file, and hashes required.
FLAGS = '--build-constraints "$constraints" --require-build-hashes'
#: The whole install step of a shared workflow.
INSTALL = f'{WRITE}uv tool install {FLAGS} "$DEVLOOP"\n'
#: What uv is given to install a wheel that is already on disk: no index, no build, no
#: download of anything, and no configuration file.
WHEEL_ONLY = "--offline --no-cache --no-config --no-index --no-build --no-python-downloads"
#: Where the build of dev-loop's own release workflow goes.
DIST = '"$RUNNER_TEMP/dist"'
#: dev-loop's own release workflow: build the wheel of this commit, and install that file.
BUILD_HERE = (
    f"{WRITE}uv build --wheel {FLAGS} --out-dir {DIST} .\n"
    f'uv tool install {WHEEL_ONLY} "$RUNNER_TEMP"/dist/dev_loop-*.whl\n'
)
#: The drift check, which runs devloop without installing it.
DRIFT_CHECK = f'{WRITE}uvx {FLAGS} --from "$DEVLOOP" devloop doctor --check\n'
#: The replay, which installs devloop from a checkout beside gtm_toolkit's packages.
REPLAY = (
    f"{WRITE}uv venv -q venv\n"
    f"uv pip install -q --python venv {FLAGS} ./devloop \\\n"
    '  "google-genai>=1.50,<2" "openai>=1.50,<2" "requests>=2.31,<3"\n'
)
