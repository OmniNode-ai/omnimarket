# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No test here reaches the ticketing node: a person's comment is waiting by default."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_hourly_tick_effect.handlers import handler_hourly_tick
from omnimarket.nodes.node_hourly_tick_effect.models.model_hourly_tick import (
    ModelNewComments,
)


@pytest.fixture(autouse=True)
def comment_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        handler_hourly_tick,
        "read_new_comments",
        lambda _since, _root: ModelNewComments(total=1, unattributed=1, complete=True),
    )
