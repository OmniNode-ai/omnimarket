# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""uv.lock agrees with pyproject.toml (OMN-27994).

Every lint group runs `uv sync --locked`, which refuses a lock that pyproject.toml has
outrun. The same condition is `uv lock --check`, so the repository asserts it on itself.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]


def test_lockfile_current() -> None:
    """`uv lock --check` over the repository's uv.lock and pyproject.toml exits 0."""
    uv = shutil.which("uv")
    assert uv is not None, "uv is required to check the lockfile"
    result = subprocess.run(
        [uv, "lock", "--check"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, (
        f"uv.lock is out of date with pyproject.toml; run `uv lock`.\n{result.stderr}"
    )
