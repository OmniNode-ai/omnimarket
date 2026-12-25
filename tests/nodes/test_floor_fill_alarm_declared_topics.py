# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm node declares its one output topic in its contract, and the handler holds no topic string of its own.

Golden: the contract's terminal event and its publish topics name the same completed-event topic.
Failing control: a handler module that spells a topic string would fail the scan of the handler sources.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_floor_fill_alarm_effect"
)
COMPLETED_TOPIC = "onex.evt.omnimarket.floor-fill-alarm-completed.v1"


def test_floor_fill_alarm_declared_topics_completed_event_is_the_terminal_and_the_publish_topic() -> (
    None
):
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    assert contract["terminal_event"] == COMPLETED_TOPIC
    assert contract["event_bus"]["publish_topics"] == [COMPLETED_TOPIC]


def test_floor_fill_alarm_declared_topics_handlers_spell_no_topic() -> None:
    for source in (NODE_DIR / "handlers").glob("*.py"):
        assert "onex.evt." not in source.read_text(encoding="utf-8"), source.name
