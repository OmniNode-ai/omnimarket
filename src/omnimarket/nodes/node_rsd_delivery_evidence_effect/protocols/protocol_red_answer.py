# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The consumer-owned port for OMN-28851."""

from typing import Protocol


class ProtocolRedAnswer(Protocol):
    def red_answered_by_later_pending(
        self, red_end: str, pending_starts: tuple[str, ...]
    ) -> bool: ...
