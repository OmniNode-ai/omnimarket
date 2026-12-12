# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Friction replay: every recorded bus-binding-degraded shape is repaired in code against a real outbox (OMN-27122).

The recorded shapes (fixtures/bus_binding_degraded_replay.json, 897 rows, key lane=dev) are queued, the actor's
replay port is bound to the real local outbox directory, and the health read fails twice before it passes.
The class is repaired when the queue holds no open row and the outbox holds no request; a read that never
passes, or a replay that leaves a request queued, leaves exactly one row open.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.bus_binding import outbox
from omnimarket.handlers.bus_binding.detector import classify_block
from omnimarket.handlers.bus_binding.exception_actor import ActorPorts, settle_case
from omnimarket.handlers.bus_binding.recovery import ALARM_CLASS
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_emit,
    create_handler_exception_queue,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionEmitRequest,
    ModelExceptionQueueRequest,
    ModelExceptionRow,
)

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "bus_binding_degraded_replay.json"
SHAPES: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["shapes"]
NOW = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)


def _open_rows(state_dir: Path) -> list[dict[str, Any]]:
    queue = state_dir / "exception-queue"
    if not queue.exists():
        return []
    return (
        create_handler_exception_queue()
        .handle(ModelExceptionQueueRequest(queue, "orchestrator"))
        .rows
    )


def _queue(state_dir: Path, shape: dict[str, Any]) -> dict[str, Any]:
    out = create_handler_exception_emit().handle(
        ModelExceptionEmitRequest(
            state_dir=state_dir / "exception-queue",
            row=ModelExceptionRow(
                cls=shape["cls"],
                key=shape["key"],
                source=shape["source"],
                evidence=shape["evidence"],
                tried=shape["tried"],
                proposed_fix=shape["proposed_fix"],
            ),
            now="2026-12-11T02:00:00Z",
        )
    )
    return {**shape, "id": out.id}


def _put_request_in_outbox(state_dir: Path) -> None:
    """A stand-in ledger append request: the outbox only stores the file, the port below removes it."""
    directory = outbox.outbox_dir(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{1:020d}_{uuid4()}.json").write_text("{}", encoding="utf-8")


def _ports(state_dir: Path, *, misses: int, drain: bool) -> ActorPorts:
    reads = {"n": 0}

    def healthy() -> bool:
        reads["n"] += 1
        return reads["n"] > misses

    def replay() -> int:
        if drain:
            for path in outbox.outbox_dir(state_dir).glob("*.json"):
                path.unlink()
        return len(list(outbox.outbox_dir(state_dir).glob("*.json")))

    return ActorPorts(
        durable_healthy=healthy,
        replay_outbox=replay,
        attempts=3,
        backoff_seconds=0.0,
        sleep=lambda _s: None,
    )


def test_bus_binding_degraded_mechanized_fixture_holds_the_recorded_shapes() -> None:
    assert sum(int(s["count"]) for s in SHAPES) == 897
    assert {classify_block(s) for s in SHAPES} == {ALARM_CLASS}


@pytest.mark.parametrize("shape", SHAPES, ids=[s["name"] for s in SHAPES])
def test_bus_binding_degraded_mechanized_repairs_after_failed_reads_and_drains_the_outbox(
    tmp_path: Path, shape: dict[str, Any]
) -> None:
    # A machine with no lane identity gets one read and no backoff: waiting cannot issue an identity.
    misses = 0 if "holds no identity" in shape["evidence"] else 2
    row = _queue(tmp_path, shape)
    _put_request_in_outbox(tmp_path)
    out = settle_case(
        tmp_path, row, _ports(tmp_path, misses=misses, drain=True), now=NOW
    )
    assert out.resolved is True
    assert _open_rows(tmp_path) == []
    assert list(outbox.outbox_dir(tmp_path).glob("*.json")) == []


def test_bus_binding_degraded_mechanized_a_read_that_never_passes_leaves_one_open_row(
    tmp_path: Path,
) -> None:
    row = _queue(tmp_path, SHAPES[0])
    out = settle_case(tmp_path, row, _ports(tmp_path, misses=99, drain=True), now=NOW)
    assert out.resolved is False
    assert len(_open_rows(tmp_path)) == 1


def test_bus_binding_degraded_mechanized_a_request_the_replay_leaves_queued_keeps_the_row_open(
    tmp_path: Path,
) -> None:
    row = _queue(tmp_path, SHAPES[0])
    _put_request_in_outbox(tmp_path)
    out = settle_case(tmp_path, row, _ports(tmp_path, misses=0, drain=False), now=NOW)
    assert out.resolved is False
    assert "replay left 1 queued" in out.how
    assert len(_open_rows(tmp_path)) == 1
