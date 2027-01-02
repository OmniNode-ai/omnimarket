# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input of the landing verb guard (OMN-19856)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ModelLandingVerbRequest:
    """One Bash call: its command, the hook payload, the hook's environment, and whether it
    comes from the main thread of a session a person reads."""

    command: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    environ: Mapping[str, str] = field(default_factory=dict)
    operator_session: bool = False
