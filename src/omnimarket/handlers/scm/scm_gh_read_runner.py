# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one read-only ``gh`` runner nodes outside the SCM handlers call through."""

from __future__ import annotations

import subprocess


def gh_runner(args: list[str]) -> tuple[int, str, str]:
    """One read-only ``gh`` call; (exit code, stdout, stderr)."""
    try:
        done = subprocess.run(
            ["gh", *args], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, "", str(error)
    return done.returncode, done.stdout, done.stderr
