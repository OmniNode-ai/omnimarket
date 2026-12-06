# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_handler_exercise_generator_compute declares and publishes its completion topic (OMN-26337)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_handler_exercise_generator_compute"
)
COMMAND_TOPIC = "onex.cmd.omnimarket.handler-exercise-generator.v1"
COMPLETED_TOPIC = "onex.evt.omnimarket.handler-exercise-generator-completed.v1"


def _contract() -> dict[str, object]:
    loaded = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_contract_terminal_event_is_the_completed_topic() -> None:
    contract = _contract()
    assert contract["terminal_event"] == COMPLETED_TOPIC
    bus = contract["event_bus"]
    assert isinstance(bus, dict)
    assert bus["publish_topics"] == [COMPLETED_TOPIC]
    assert bus["subscribe_topics"] == [COMMAND_TOPIC]


def test_contract_outputs_name_the_events_and_the_gaps() -> None:
    outputs = _contract()["outputs"]
    assert isinstance(outputs, dict)
    assert set(outputs) == {"events", "without_event"}
