# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The publisher the daily report tick sends its check command through (OMN-27843)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol


class ProtocolDailyReportCheckPublisher(Protocol):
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


class ProtocolDailyReportCheckTopic(Protocol):
    """The command topic the node's contract declares for the check, read by the entry point."""

    @property
    def topic(self) -> str: ...


__all__ = ["ProtocolDailyReportCheckPublisher", "ProtocolDailyReportCheckTopic"]
