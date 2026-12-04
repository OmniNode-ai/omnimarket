# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The floor-fill alarm check routes requests to its declared terminal topic."""

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_floor_fill_alarm_effect/contract.yaml"
)


def test_floor_fill_alarm_terminal_event_is_published() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert (
        contract["terminal_event"]
        == "onex.evt.omnimarket.floor-fill-alarm-completed.v1"
    )
    assert contract["terminal_event"] in contract["event_bus"]["publish_topics"]
    command = contract["runtime_dispatch"]["command_topic"]
    assert command in contract["event_bus"]["subscribe_topics"]
    assert contract["handler_routing"]["handlers"][0]["topic"] == command
