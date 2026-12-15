# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The process environment as one injected mapping.

A node's entry point takes its environment as a parameter; this adapter is the one place that
hands it the running process's own.
"""

from __future__ import annotations

import os
from collections.abc import Mapping


def process_environment() -> Mapping[str, str]:
    """The environment of the running process."""
    return os.environ
