# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Retry with backoff for a transient health read, and one provisioning MSG per machine without identity (OMN-21959)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.bus_binding.exception_actor import ActorPorts, settle_case
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_queue,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionQueueRequest,
)

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "bus_binding_degraded_replay.json"
SHAPES = {
    s["name"]: s for s in json.loads(FIXTURE.read_text(encoding="utf-8"))["shapes"]
}
NOW = datetime(2026, 12, 7, 20, 50, tzinfo=UTC)


def open_rows(state_dir: Path) -> list[dict[str, Any]]:
    queue = state_dir / "exception-queue"
    if not queue.exists():
        return []
    return (
        create_handler_exception_queue()
        .handle(ModelExceptionQueueRequest(queue, "orchestrator"))
        .rows
    )


class Script:
    """Health reads that fail ``misses`` times then pass; records sleeps, replays and provisioning MSGs."""

    def __init__(self, misses: int, remaining: int = 0) -> None:
        self.misses = misses
        self.reads = 0
        self.sleeps: list[float] = []
        self.replays = 0
        self.remaining = remaining
        self.msgs: list[tuple[str, str]] = []

    def healthy(self) -> bool:
        self.reads += 1
        return self.reads > self.misses

    def replay(self) -> int:
        self.replays += 1
        return self.remaining

    def route(self, machine: str, evidence: str) -> str:
        self.msgs.append((machine, evidence))
        return f"MSG-{machine}"

    def ports(self, machine: str = "h202") -> ActorPorts:
        return ActorPorts(
            durable_healthy=self.healthy,
            replay_outbox=self.replay,
            machine=machine,
            route_to_provisioning=self.route,
            attempts=4,
            backoff_seconds=2.0,
            sleep=self.sleeps.append,
        )


def test_bus_binding_exception_actor_timeout_then_healthy_resolves_with_backoff_and_replay(
    tmp_path: Path,
) -> None:
    script = Script(misses=2)
    out = settle_case(tmp_path, SHAPES["health-read-timeout"], script.ports(), now=NOW)
    assert out.resolved is True
    assert out.emitted == ""
    assert script.sleeps == [2.0, 4.0]
    assert script.replays == 1
    assert open_rows(tmp_path) == []


def test_bus_binding_exception_actor_timeout_never_healthy_emits_one_row_after_all_attempts(
    tmp_path: Path,
) -> None:
    script = Script(misses=99)
    out = settle_case(tmp_path, SHAPES["health-read-timeout"], script.ports(), now=NOW)
    assert out.resolved is False
    assert script.reads == 4
    assert script.sleeps == [2.0, 4.0, 8.0]
    assert script.replays == 0
    assert len(open_rows(tmp_path)) == 1


def test_bus_binding_exception_actor_no_identity_routes_one_msg_per_machine_and_writes_no_row(
    tmp_path: Path,
) -> None:
    row = SHAPES["no-lane-identity"]
    script = Script(misses=99)
    first = settle_case(tmp_path, row, script.ports("h202"), now=NOW)
    again = settle_case(tmp_path, row, script.ports("h202"), now=NOW)
    other = settle_case(tmp_path, row, script.ports("h203"), now=NOW)
    assert first.emitted == "msg:MSG-h202"
    assert again.emitted == "msg:already-routed"
    assert other.emitted == "msg:MSG-h203"
    assert [m for m, _ in script.msgs] == ["h202", "h203"]
    assert script.sleeps == []
    assert open_rows(tmp_path) == []


def test_bus_binding_exception_actor_no_identity_resolves_when_the_identity_arrives(
    tmp_path: Path,
) -> None:
    script = Script(misses=0)
    out = settle_case(tmp_path, SHAPES["no-lane-identity"], script.ports(), now=NOW)
    assert out.resolved is True
    assert script.msgs == []
