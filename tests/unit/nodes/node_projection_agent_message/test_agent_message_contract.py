# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection node reads the declared agent message topic, exposes its table through the projection API, and holds no topic in code."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_projection_agent_message.handlers.handler_agent_message_writer import (
    AgentMessageRowWriter,
)
from omnimarket.projection.discovery import build_projection_topic_map

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
NODE = ROOT / "src/omnimarket/nodes/node_projection_agent_message"
TOPIC = "onex.evt.omnimarket.agent-message.v1"


def _contract() -> dict[str, object]:
    loaded = yaml.safe_load((NODE / "contract.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def test_the_node_subscribes_to_the_agent_message_topic_only() -> None:
    event_bus = _contract()["event_bus"]
    assert isinstance(event_bus, dict)
    assert event_bus["subscribe_topics"] == [TOPIC]


def test_the_topic_is_the_one_the_sender_node_publishes() -> None:
    sender = yaml.safe_load(
        (
            ROOT / "src/omnimarket/nodes/node_agent_message_effect/contract.yaml"
        ).read_text()
    )
    assert sender["event_bus"]["publish_topics"] == [TOPIC]


def test_the_writer_reads_its_topic_from_the_contract() -> None:
    assert AgentMessageRowWriter().subscribe_topics == [TOPIC]


def test_the_table_is_served_by_the_projection_api_with_its_cached_read() -> None:
    topic_map = build_projection_topic_map()
    served = [c for c in topic_map.values() if c.table == "agent_message_board"]
    assert len(served) == 1
    assert "sender_verified" in served[0].columns
    assert "refusal_reason" in served[0].columns
    assert "vote_count" in served[0].columns


def test_the_contract_declares_the_sender_proof_as_not_deployed() -> None:
    proof = _contract()["sender_proof"]
    assert isinstance(proof, dict)
    assert proof["deployed"] is False


DLQ_TOPIC = "onex.evt.omnimarket.agent-message-dlq.v1"
HANDLERS = "omnimarket.nodes.node_projection_agent_message.handlers"


def test_the_dead_letter_topic_is_the_one_the_node_publishes() -> None:
    event_bus = _contract()["event_bus"]
    assert isinstance(event_bus, dict)
    assert event_bus["publish_topics"] == [DLQ_TOPIC]
    assert event_bus["dlq_topics"] == [DLQ_TOPIC]


def _handler_modules(node: object) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        handler = node.get("handler")
        if isinstance(handler, dict) and isinstance(handler.get("module"), str):
            found.add(handler["module"])
        for value in node.values():
            found |= _handler_modules(value)
    elif isinstance(node, list):
        for value in node:
            found |= _handler_modules(value)
    return found


def test_every_handler_module_of_the_node_is_bound_by_its_contract() -> None:
    bound = _handler_modules(_contract())
    on_disk = {
        f"{HANDLERS}.{path.stem}" for path in (NODE / "handlers").glob("handler_*.py")
    }
    assert on_disk
    assert on_disk <= bound


def test_the_board_exposure_declares_a_cursor_column_the_table_carries() -> None:
    topic_map = build_projection_topic_map()
    served = [c for c in topic_map.values() if c.table == "agent_message_board"]
    assert served[0].cursor_column == "projection_cursor"
    assert "projection_cursor" in served[0].columns
    create = (NODE / "migrations/0000_create_agent_messages.sql").read_text()
    assert "projection_cursor BIGSERIAL" in create
    assert "m.projection_cursor" in create


def test_the_board_exposure_is_served_by_a_deployed_writer() -> None:
    """OMN-28236: the API answered 503 not_yet_bus_backed while the writer and the table existed."""
    topic_map = build_projection_topic_map()
    (served,) = [c for c in topic_map.values() if c.table == "agent_message_board"]
    assert served.bus_backed is True
    assert served.key_columns == ("source_partition", "source_offset")
