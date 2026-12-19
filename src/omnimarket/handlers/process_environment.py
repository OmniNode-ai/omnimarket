# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The process environment, read and written in one place outside the node packages.

A node takes the environment as an argument; the entry point that has none binds it here.
"""

from __future__ import annotations

import os
from collections.abc import Mapping


def process_environment() -> Mapping[str, str]:
    """The environment of this process."""
    return os.environ


def export_to_process_environment(name: str, value: str) -> None:
    """Set one variable for the readers in this process that take theirs from it."""
    os.environ[name] = value
