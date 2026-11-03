# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The wall clock as a ProtocolClock."""

from __future__ import annotations

from datetime import UTC, datetime


class SystemClock:
    """Implements ProtocolClock with the system time in UTC."""

    def now(self) -> datetime:
        return datetime.now(UTC)
