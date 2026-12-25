# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_delegation_health_read_effect: a command in, counts out, a verdict from them (OMN-23552)."""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

import pytest
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.nodes.node_delegation_health_compute.handlers.handler_delegation_health import (
    HandlerDelegationHealth,
)
from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    EnumDelegationHealthVerdict,
)
from omnimarket.nodes.node_delegation_health_read_effect.handlers import (
    handler_delegation_health_read as reader,
)
from omnimarket.nodes.node_delegation_health_read_effect.models.model_delegation_health_read import (
    ModelDelegationHealthReadCommand,
    ModelDelegationHealthReadResult,
)
from omnimarket.nodes.node_delegation_health_read_effect.overlay import (
    ModelDelegationHealthReadOverlay,
)

pytestmark = pytest.mark.unit

EMPTY_DAY = {
    "db_now": "2026-12-25 16:00:00+00",
    "total": 301,
    "newest": "2026-12-22 02:38:30+00",
    "has_cause": False,
    "models": [],
    "backends": [],
    "runs": {"h1": 0, "window": 0, "h24": 0},
    "causes": [],
}


@pytest.mark.asyncio
async def test_a_command_on_the_bus_ends_in_counts_the_compute_judges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_delegation_health_read_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    command_topic = contract["event_bus"]["subscribe_topics"][0]
    terminal_topic = contract["terminal_event"]
    settings = ModelDelegationHealthReadOverlay(
        kubectl_command=("kubectl",),
        namespace="ns-x",
        workload="deploy/pg-x",
        database="db_x",
        db_user="user_x",
        quiet_minutes=120,
        timeout_seconds=30,
    )
    monkeypatch.setattr(reader, "load_overlay", lambda: settings)
    monkeypatch.setattr(
        reader, "run_process", lambda *_: (0, json.dumps(EMPTY_DAY), "")
    )
    bus = EventBusInmemory()
    await bus.start()
    answers: list[ModelDelegationHealthReadResult] = []

    async def on_command(message: Any) -> None:
        command = ModelDelegationHealthReadCommand.model_validate_json(message.value)
        result = reader.HandlerDelegationHealthRead().handle(command)
        await bus.publish(terminal_topic, None, result.model_dump_json().encode())

    async def on_terminal(message: Any) -> None:
        answers.append(
            ModelDelegationHealthReadResult.model_validate_json(message.value)
        )

    await bus.subscribe(command_topic, on_message=on_command, group_id="read")
    await bus.subscribe(terminal_topic, on_message=on_terminal, group_id="caller")
    await bus.publish(
        command_topic,
        None,
        ModelDelegationHealthReadCommand(correlation_id="c-1")
        .model_dump_json()
        .encode(),
    )
    await bus.close()

    assert [a.correlation_id for a in answers] == ["c-1"]
    assert answers[0].request.total_rows == 301
    verdict = HandlerDelegationHealth().handle(answers[0].request)
    assert verdict.verdict is not EnumDelegationHealthVerdict.UNREADABLE
