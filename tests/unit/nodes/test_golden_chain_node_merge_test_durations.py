# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain for node_merge_test_durations: contract to handler to typed result."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from tests.runtime_local_compat import LocalRuntimeBusAdapter

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_CONTRACT = _ROOT / "src/omnimarket/nodes/node_merge_test_durations/contract.yaml"


def test_golden_chain_orders_a_shard_through_the_declared_handler() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    declared = contract["handler"]
    handler = getattr(importlib.import_module(declared["module"]), declared["class"])
    models = importlib.import_module(contract["input_model"]["module"])
    request = getattr(models, contract["input_model"]["name"])(
        planned_files=("tests/z/test_long.py", "tests/a_test.py"),
        item_files=("tests/a_test.py", "tests/z/test_long.py"),
    )

    result = handler().handle(request)

    assert result.collection_files == ("tests/a_test.py", "tests/z/test_long.py")
    assert result.item_order == (1, 0)


def test_the_declared_caller_loads_the_handler_module() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    (caller,) = contract["runtime_dispatch"]["callers"]
    text = (_ROOT / caller["path"]).read_text(encoding="utf-8")
    assert f"-p {contract['handler']['module']}" in text


async def _over_the_bus(payload: bytes) -> list[Any]:
    """Send one command on the declared topic; return what the terminal topic got."""
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    declared = contract["handler"]
    handler = getattr(importlib.import_module(declared["module"]), declared["class"])
    models = importlib.import_module(contract["input_model"]["module"])
    (command,) = contract["event_bus"]["subscribe_topics"]
    assert command == "onex.cmd.omnimarket.test-shard-order.v1"
    terminal = contract["terminal_event"]
    assert contract["event_bus"]["publish_topics"] == [terminal]
    bus = EventBusInmemory()
    await bus.start()
    try:
        adapter = LocalRuntimeBusAdapter(
            handler=handler(),
            handler_name=contract["name"],
            input_model_cls=getattr(models, contract["input_model"]["name"]),
            output_topic=terminal,
            bus=bus,
        )
        await bus.subscribe(command, on_message=adapter.on_message, group_id="golden")
        await bus.publish(command, None, payload)
        return list(await bus.get_event_history(topic=terminal))
    finally:
        await bus.close()


def test_golden_chain_answers_a_command_on_the_declared_topics() -> None:
    payload = (
        b'{"planned_files": ["tests/z/test_long.py", "tests/a_test.py"],'
        b' "item_files": ["tests/a_test.py", "tests/z/test_long.py"]}'
    )

    (answer,) = asyncio.run(_over_the_bus(payload))

    assert answer.topic == "onex.evt.omnimarket.test-shard-ordered.v1"
    assert json.loads(answer.value)["item_order"] == [1, 0]


def test_error_chain_gives_no_terminal_event_for_a_malformed_command() -> None:
    assert asyncio.run(_over_the_bus(b'{"planned": []}')) == []
