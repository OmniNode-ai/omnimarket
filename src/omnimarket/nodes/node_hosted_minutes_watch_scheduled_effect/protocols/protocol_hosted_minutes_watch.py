# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The private hosted minutes watch the scheduled run calls: one request, one result."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_private_hosted_minutes_watch_effect.models import (
    ModelHostedMinutesWatchRequest,
    ModelHostedMinutesWatchResult,
)


class ProtocolHostedMinutesWatch(Protocol):
    def handle(
        self, request: ModelHostedMinutesWatchRequest
    ) -> ModelHostedMinutesWatchResult: ...
