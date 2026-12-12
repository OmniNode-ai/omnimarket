# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The exception class bus-binding-degraded: detector, actor and replay, keyed by lane (OMN-27066).

The recorded shapes (fixtures/bus_binding_degraded_replay.json) are the in-memory fallback the queue held under key
lane=dev: a TimeoutError health read, a broker that did not answer, and a LabRunBusError identity refusal. The
control row is a refusal that persists after the retry: it stays queued for the operator.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.bus_binding.detector import classify_block
from omnimarket.handlers.bus_binding.exception_actor import ActorPorts, settle_case
from omnimarket.handlers.bus_binding.recovery import ALARM_CLASS
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_queue,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionQueueRequest,
)

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "bus_binding_degraded_replay.json"
SHAPES: dict[str, dict[str, Any]] = {
    s["name"]: s for s in json.loads(FIXTURE.read_text(encoding="utf-8"))["shapes"]
}
NOW = datetime(2026, 12, 7, 20, 50, tzinfo=UTC)
IDENTITY = SHAPES["no-lane-identity"]
TIMEOUT = SHAPES["health-read-timeout"]


class Reads:
    """A durable health read that fails ``misses`` times, then passes; counts reads, sleeps and replays."""

    def __init__(self, misses: int) -> None:
        self.misses = misses
        self.reads = 0
        self.sleeps: list[float] = []
        self.replays = 0

    def ports(self) -> ActorPorts:
        def healthy() -> bool:
            self.reads += 1
            return self.reads > self.misses

        def replay() -> int:
            self.replays += 1
            return 0

        return ActorPorts(
            durable_healthy=healthy, replay_outbox=replay, sleep=self.sleeps.append
        )


def open_rows(state_dir: Path) -> list[dict[str, Any]]:
    queue = state_dir / "exception-queue"
    if not queue.exists():
        return []
    return (
        create_handler_exception_queue()
        .handle(ModelExceptionQueueRequest(queue, "orchestrator"))
        .rows
    )


def test_bus_binding_degraded_detector_treats_identity_refusal_and_timeout_as_one_class_keyed_by_lane() -> (
    None
):
    assert "LabRunBusError" in IDENTITY["evidence"]
    assert "TimeoutError" in TIMEOUT["evidence"]
    assert classify_block(IDENTITY) == classify_block(TIMEOUT) == ALARM_CLASS
    assert {IDENTITY["key"], TIMEOUT["key"]} == {"lane=dev"}


def test_bus_binding_degraded_actor_retries_the_identity_refusal_once_without_backoff(
    tmp_path: Path,
) -> None:
    reads = Reads(misses=1)
    out = settle_case(tmp_path, IDENTITY, reads.ports(), now=NOW)
    assert out.resolved is True
    assert reads.reads == 2
    assert reads.sleeps == []
    assert reads.replays == 1
    assert open_rows(tmp_path) == []


def test_bus_binding_degraded_actor_retries_a_timeout_and_replays_the_outbox(
    tmp_path: Path,
) -> None:
    reads = Reads(misses=2)
    out = settle_case(tmp_path, TIMEOUT, reads.ports(), now=NOW)
    assert out.resolved is True
    assert reads.reads == 3
    assert len(reads.sleeps) == 2
    assert reads.replays == 1
    assert open_rows(tmp_path) == []


def test_bus_binding_degraded_replay_leaves_only_the_persisting_refusal_queued(
    tmp_path: Path,
) -> None:
    recovered = Reads(misses=0)
    for name in ("health-read-timeout", "broker-unreachable"):
        assert settle_case(tmp_path, SHAPES[name], recovered.ports(), now=NOW).resolved

    persisting = Reads(misses=99)
    control = settle_case(tmp_path, IDENTITY, persisting.ports(), now=NOW)

    assert persisting.reads == 2
    assert control.resolved is False
    assert control.emitted.startswith("appended:")
    rows = open_rows(tmp_path)
    assert [(r["cls"], r["key"]) for r in rows] == [(ALARM_CLASS, "lane=dev")]
    assert "lane identity" in rows[0]["tried"]
