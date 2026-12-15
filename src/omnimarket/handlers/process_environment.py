# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The process environment, taken once at a process edge and handed to a node as an injected mapping.

A node never reads the process environment itself (RULING 2026-12-11T22:33:08Z: settings are read through the injected
settings store). An entry point calls ``process_environment()`` and passes the mapping down, so a test passes its own.
"""

from __future__ import annotations

import os
from collections.abc import Mapping


def process_environment() -> Mapping[str, str]:
    """A snapshot of this process's environment."""
    return dict(os.environ)


__all__ = ["process_environment"]
