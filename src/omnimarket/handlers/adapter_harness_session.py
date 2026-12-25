# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place a coding harness's session identity is read from the process it started (OMN-17427).

A harness starts a hook, a monitor or an MCP server and says who the session is in process variables; no file or store
holds that, since it is different for every process. It is not a node setting, so node packages call these functions
with the variable names their settings name and never read the process environment themselves.
"""

from __future__ import annotations

import os
from collections.abc import Iterable

__all__ = ["session_value", "session_variables"]


def session_value(name: str) -> str:
    """What the harness put in ``name``, or an empty string."""
    return os.environ.get(name, "").strip()


def session_variables(names: Iterable[str]) -> list[str]:
    """``NAME=value`` for each of ``names`` this process holds, to hand on to a command that acts for the session."""
    return [f"{name}={os.environ[name]}" for name in names if os.environ.get(name)]
