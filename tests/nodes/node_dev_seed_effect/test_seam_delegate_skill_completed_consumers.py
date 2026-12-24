# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Seam: the dev seed's delegate-skill records against the log persistence reader.

``onex seed --bus kafka`` publishes fixture delegation terminals that the log
persistence node consumes. The node routes each topic to one verdict model:
the completed topic takes only ``status="completed"`` and the failed topic only
``status="failed"``. A failed fixture run published on the completed topic is
refused, so every record must go out on the topic its status names.

The records also carry ``data_source`` and ``emitted_at``, which the declared
event models forbid; the handler drops both through the terminal projection
before validating.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from click.testing import CliRunner
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.cli import cli_seed
from omnimarket.events.topics import (
    DELEGATE_SKILL_COMPLETED_TOPIC_V1,
    DELEGATE_SKILL_FAILED_TOPIC_V1,
)
from omnimarket.nodes.node_dev_seed_effect.handlers.handler_dev_seed import (
    HandlerDevSeed,
)
from omnimarket.nodes.node_log_persistence_effect.handlers.handler_log_persistence_effect import (
    NodeLogPersistenceEffect,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter

pytestmark = pytest.mark.unit


class _CapturingBus:
    def __init__(self) -> None:
        self.published: list[tuple[str, bytes]] = []

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> object:
        self.published.append((topic, value))
        return None


def _published_by_the_seed(monkeypatch: pytest.MonkeyPatch) -> _CapturingBus:
    """What ``onex seed --bus kafka`` puts on the bus, through the real command."""
    captured = _CapturingBus()

    @asynccontextmanager
    async def _fake_open(**_kwargs: object) -> AsyncIterator[_CapturingBus]:
        yield captured

    monkeypatch.setattr(cli_seed, "open_lab_run_bus", _fake_open)
    result = CliRunner().invoke(
        cli_seed.seed_command,
        ["--bus", "kafka", "--kafka-bootstrap", "broker.invalid:9092"],
    )
    assert result.exit_code == 0, result.output
    return captured


def _runtime_input(
    topic: str, value: bytes, db: InmemoryDatabaseAdapter
) -> dict[str, object]:
    """The mapping the runtime's db_io projection arm hands ``handle``."""
    envelope = ModelEventEnvelope[dict[str, object]].model_validate_json(value)
    return {
        **envelope.payload,
        "_db": db,
        "_topic": topic,
        "_envelope_id": envelope.envelope_id,
        "_envelope_timestamp": envelope.envelope_timestamp,
    }


def test_every_seed_record_validates_in_the_log_persistence_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published = _published_by_the_seed(monkeypatch).published
    runs = HandlerDevSeed().load_fixture_set().runs
    assert len(published) == len(runs)

    db = InmemoryDatabaseAdapter()
    refused: list[str] = []
    for topic, value in published:
        try:
            NodeLogPersistenceEffect().handle(_runtime_input(topic, value, db))
        except ValueError as exc:
            refused.append(f"{topic}: {exc}")

    assert refused == []
    levels = sorted(row["level"] for row in db.query("log_entries"))
    assert levels == sorted(
        "info" if run.status == "completed" else "error" for run in runs
    )


def test_seed_publishes_each_record_on_the_topic_its_status_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    topic_for_status = {
        "completed": DELEGATE_SKILL_COMPLETED_TOPIC_V1,
        "failed": DELEGATE_SKILL_FAILED_TOPIC_V1,
    }
    published = _published_by_the_seed(monkeypatch).published
    statuses = [
        ModelEventEnvelope[dict[str, object]]
        .model_validate_json(value)
        .payload["status"]
        for _topic, value in published
    ]

    assert set(statuses) == {"completed", "failed"}
    assert [topic for topic, _value in published] == [
        topic_for_status[str(status)] for status in statuses
    ]
