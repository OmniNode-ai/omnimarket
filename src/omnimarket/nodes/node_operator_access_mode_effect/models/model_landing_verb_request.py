# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input of the landing verb guard (OMN-19856)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ModelLandingVerbRequest:
    """One Bash call: its command, the hook payload and the launcher-declared lane."""

    command: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    declared_lane: str = ""
