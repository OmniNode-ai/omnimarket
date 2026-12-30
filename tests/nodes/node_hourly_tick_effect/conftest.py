# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No test here reaches the ticketing node or the shared lane queue store."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_hourly_tick_effect.handlers import handler_hourly_tick
from omnimarket.nodes.node_hourly_tick_effect.models.model_hourly_tick import (
    ModelNewComments,
    ModelTickUnreadRequest,
    ModelTickUnreadResult,
)


@pytest.fixture(autouse=True)
def comment_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        handler_hourly_tick,
        "read_new_comments",
        lambda _since, _root: ModelNewComments(total=1, unattributed=1, complete=True),
    )


@pytest.fixture(autouse=True)
def unread_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    def keep(_request: ModelTickUnreadRequest) -> ModelTickUnreadResult:
        return ModelTickUnreadResult(outcome="already-open")

    monkeypatch.setattr(handler_hourly_tick, "queue_unread_readings", keep)
