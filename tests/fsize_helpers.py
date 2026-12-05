"""Run Python in a child process whose files cannot grow past a size limit.

A write past the limit fails part-way with EFBIG (``SIGXFSZ`` is ignored), the way a full
disk does, for old and new code alike. It runs in a child because pytest's own output
capture writes to temporary files that the limit would also cut.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

PRELUDE = """\
import resource, signal
def limit(size: int) -> None:
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, hard))
"""


def run_limited(
    code: str, cwd: Path, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run ``code`` in a child Python; it calls ``limit(size)`` once its imports are done."""
    return subprocess.run(
        [sys.executable, "-c", PRELUDE + code],
        cwd=cwd,
        env={**(os.environ if env is None else env), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
