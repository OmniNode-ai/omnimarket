# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared fixtures for the agent message node tests: a fake bus that stores what is published and replays it to a reader."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    HandlerAgentMessage,
)
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from tests.unit.nodes.node_agent_message_effect.agent_directory_fakes import (
    FakeAgentDirectory,
)


class FakeBus:
    """Both sides of the bus in memory: the emit effect's publish adapter and the reader's read to the end."""

    def __init__(self) -> None:
        self.records: list[tuple[str, bytes]] = []
        self.published_topics: list[str] = []

    def publish(
        self,
        topic: str,
        payload: object,
        *,
        key: str | None,
        correlation_id: str | None,
        content_event_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.published_topics.append(topic)
        self.records.append((topic, json.dumps(payload).encode()))

    async def read_to_end(self, topic: str) -> list[bytes]:
        return [value for stored_topic, value in self.records if stored_topic == topic]


@pytest.fixture(autouse=True)
def _spool_only_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    """No broker in unit tests: the declared spool-only opt-out; the fake bus is injected explicitly."""
    monkeypatch.setenv("ONEX_EMIT_EFFECT_SPOOL_ONLY", "true")
    monkeypatch.delenv("KAFKA_BOOTSTRAP_SERVERS", raising=False)


@pytest.fixture
def bus() -> FakeBus:
    return FakeBus()


@pytest.fixture
def handler(bus: FakeBus, tmp_path: Path) -> HandlerAgentMessage:
    emitter = HandlerEventEmitEffect(publish_adapter=bus, spool_dir=tmp_path / "spool")
    return HandlerAgentMessage(
        emitter=emitter,
        bus=bus,
        registry=FakeAgentDirectory(),
    )


def message_fields(**updates: object) -> dict[str, object]:
    """One valid message, in the wire spelling (the sender cell is ``from``)."""
    fields: dict[str, object] = {
        "from": "lane-a",
        "to": "lane-b",
        "thread": "thread-1",
        "kind": "message",
        "text": "please look at the branch",
        "sent_at": "2026-11-23T13:30:00+00:00",
        "platform": "claude",
    }
    fields.update(updates)
    return fields
