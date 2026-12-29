# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The port of the pool's usage notice step (OMN-23607): the verdict it asks about the notices it read.

Production wires the usage verdict node's ``HandlerPoolNoticeVerdict``.
"""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.engine_login import (
    ModelEngineLoginStayOff,
    ModelEngineLoginUsageNoticeSet,
)


class ProtocolPoolNoticeVerdict(Protocol):
    def reading_age_seconds(self) -> int | None:
        """How old a notice may be and still count, ``None`` when no thresholds are installed."""
        ...

    def handle(
        self, request: ModelEngineLoginUsageNoticeSet
    ) -> ModelEngineLoginStayOff:
        """Judge the notices and name the labels that are drain or limited."""
        ...
