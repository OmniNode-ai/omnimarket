# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The publisher the C15 check trigger sends its command through (OMN-26963)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol


class ProtocolC15CommandPublisher(Protocol):
    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool: ...


__all__ = ["ProtocolC15CommandPublisher"]
