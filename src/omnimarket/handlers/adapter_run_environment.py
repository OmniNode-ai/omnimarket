# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place the process environment carries which onex environment a run uses.

OMN-27629 AC12: ``onex --dev`` and ``onex --staging`` pick an environment for one run.
The launcher takes the flag off the command line and records it here; every onex the
run starts (the onex TUI runs the onex CLI for its work) reads it back. This is a
command-line layer value, not a node setting, so node packages call these two
functions and never read the process environment themselves.
"""

from __future__ import annotations

import os
from typing import Final

__all__ = ["RUN_ENVIRONMENT_ENV", "run_environment", "set_run_environment"]

RUN_ENVIRONMENT_ENV: Final[str] = "ONEX_ENV"


def run_environment() -> str:
    """The environment this run was told to use, or an empty string."""
    return os.environ.get(RUN_ENVIRONMENT_ENV, "").strip()


def set_run_environment(name: str) -> None:
    """Record ``name`` for this run and for every onex it starts."""
    os.environ[RUN_ENVIRONMENT_ENV] = name
