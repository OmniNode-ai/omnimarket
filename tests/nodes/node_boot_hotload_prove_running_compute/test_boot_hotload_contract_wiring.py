# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_boot_hotload_prove_running_compute declares the command it is called by and the event it answers with."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_boot_hotload_prove_running_compute/contract.yaml"
)


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(loaded, dict)
    return loaded


def test_the_requested_command_is_subscribed_and_routed_to_the_handler() -> None:
    contract = _contract()
    command = contract["topics"]["prove_running_requested"]

    assert contract["event_bus"]["subscribe_topics"] == [command]
    assert contract["runtime_dispatch"]["command_topic"] == command
    assert [h["topic"] for h in contract["handler_routing"]["handlers"]] == [command]


def test_the_read_event_is_the_terminal_and_the_published_topic() -> None:
    contract = _contract()
    event = contract["topics"]["prove_running_read"]

    assert contract["event_bus"]["publish_topics"] == [event]
    assert contract["terminal_event"] == event


def test_the_read_event_topic_is_the_declared_name() -> None:
    contract = _contract()

    assert (
        contract["terminal_event"]
        == "onex.evt.omnimarket.boot-hotload-prove-running-read.v1"
    )


def test_the_handler_reads_a_ready_body_and_returns_five_readings() -> None:
    import json

    from omnimarket.models.boot_hotload.model_boot_hotload import (
        ModelBootHotloadRequest,
    )
    from omnimarket.nodes.node_boot_hotload_prove_running_compute.handlers.handler_boot_hotload_prove_running import (
        HandlerBootHotloadProveRunning,
    )

    fixture = Path(__file__).parent / "fixtures" / "dev_runtime_ready_2026-12-15.json"
    request = ModelBootHotloadRequest(
        target="dev",
        read_at="2026-12-15T00:00:00Z",
        ready=json.loads(fixture.read_text()),
        parse_counts=None,
    )

    result = HandlerBootHotloadProveRunning().handle(request)

    assert [i.item for i in result.items] == ["W138", "W139", "W140", "W141", "W150"]
    assert {i.verdict for i in result.items} == {"NOT_RUNNING"}
