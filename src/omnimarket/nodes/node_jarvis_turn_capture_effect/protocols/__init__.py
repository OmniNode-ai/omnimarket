# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the capture handler needs from a publisher."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol


class ProtocolAgentTurnPublisher(Protocol):
    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool:
        """True only once the broker acknowledged the record."""
        ...


__all__: list[str] = ["ProtocolAgentTurnPublisher"]
