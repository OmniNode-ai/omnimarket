# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Port: the events table read."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from omnimarket.nodes.node_capture_arrival_compare_effect.models import (
    ModelArrivedCount,
)


class ProtocolArrivedReader(Protocol):
    def read(self, start: datetime, end: datetime) -> Sequence[ModelArrivedCount]:
        """Distinct events per host and source in [start, end). Raises when unreadable."""


__all__ = ["ProtocolArrivedReader"]
