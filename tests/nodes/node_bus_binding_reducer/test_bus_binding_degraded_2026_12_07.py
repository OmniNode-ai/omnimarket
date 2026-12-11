# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Detector, actor and friction replay for the bus-binding-degraded rows recorded on 2026-12-07 (OMN-27074)."""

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
    create_handler_exception_emit,
    create_handler_exception_queue,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionEmitRequest,
    ModelExceptionQueueRequest,
    ModelExceptionRow,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).parent / "fixtures" / "bus_binding_degraded_2026_12_07_rows.json"
)
ROWS: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["rows"]
IDENTITY = [r for r in ROWS if r["shape"] == "no-lane-identity"]
TIMEOUT = [r for r in ROWS if r["shape"] == "health-read-timeout"]
NOW = datetime(2026, 12, 9, 18, 0, tzinfo=UTC)


def ports(*, healthy: bool, remaining: int = 0) -> ActorPorts:
    return ActorPorts(
        durable_healthy=lambda: healthy,
        replay_outbox=lambda: remaining,
        attempts=2,
        backoff_seconds=0.0,
        sleep=lambda _s: None,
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


def queue_row(state_dir: Path, rec: dict[str, Any]) -> str:
    out = create_handler_exception_emit().handle(
        ModelExceptionEmitRequest(
            state_dir=state_dir / "exception-queue",
            row=ModelExceptionRow(
                cls=rec["cls"],
                key=rec["key"],
                source=rec["source"],
                evidence=rec["evidence"],
                tried=rec["tried"],
                proposed_fix=rec["proposed_fix"],
            ),
            now="2026-12-07T03:35:01Z",
        )
    )
    assert out.status == "appended"
    return out.id


def test_bus_binding_degraded_detector_fixture_holds_both_recorded_shapes() -> None:
    assert len(ROWS) == 7
    assert len(IDENTITY) == 4
    assert len(TIMEOUT) == 3
    assert {r["key"] for r in ROWS} == {"lane=dev"}


@pytest.mark.parametrize("rec", ROWS, ids=[r["id"][:19] for r in ROWS])
def test_bus_binding_degraded_detector_classifies_identity_and_timeout_as_one_class(
    rec: dict[str, Any],
) -> None:
    assert classify_block(rec) == ALARM_CLASS


def test_bus_binding_degraded_detector_keys_every_row_by_lane() -> None:
    assert {(classify_block(r), r["key"]) for r in ROWS} == {(ALARM_CLASS, "lane=dev")}


@pytest.mark.parametrize("rec", ROWS, ids=[r["id"][:19] for r in ROWS])
def test_bus_binding_degraded_actor_resolves_when_the_retry_passes(
    tmp_path: Path, rec: dict[str, Any]
) -> None:
    case_id = queue_row(tmp_path, rec)
    out = settle_case(tmp_path, {**rec, "id": case_id}, ports(healthy=True), now=NOW)
    assert out.resolved is True
    assert out.emitted == ""
    assert open_rows(tmp_path) == []


def test_bus_binding_degraded_actor_replays_the_outbox_and_stays_open_while_requests_remain(
    tmp_path: Path,
) -> None:
    out = settle_case(tmp_path, TIMEOUT[0], ports(healthy=True, remaining=3), now=NOW)
    assert out.resolved is False
    assert "replay left 3 queued" in out.how
    assert len(open_rows(tmp_path)) == 1


def test_bus_binding_degraded_actor_identity_refusal_that_persists_stays_open_naming_identity(
    tmp_path: Path,
) -> None:
    out = settle_case(tmp_path, IDENTITY[0], ports(healthy=False), now=NOW)
    assert out.resolved is False
    assert "lane identity" in out.how
    rows = open_rows(tmp_path)
    assert len(rows) == 1
    assert "lane identity" in rows[0]["tried"]


def test_bus_binding_degraded_replay_recorded_rows_clear_the_queue_once_the_retry_passes(
    tmp_path: Path,
) -> None:
    for rec in ROWS:
        case_id = queue_row(tmp_path, rec)
        assert open_rows(tmp_path), "the class is open before the actor runs"
        out = settle_case(
            tmp_path, {**rec, "id": case_id}, ports(healthy=True), now=NOW
        )
        assert out.resolved is True
    assert open_rows(tmp_path) == []


def test_bus_binding_degraded_replay_control_row_whose_retry_still_fails_stays_queued(
    tmp_path: Path,
) -> None:
    resolved_id = queue_row(tmp_path, TIMEOUT[0])
    settle_case(
        tmp_path, {**TIMEOUT[0], "id": resolved_id}, ports(healthy=True), now=NOW
    )
    control = settle_case(tmp_path, IDENTITY[0], ports(healthy=False), now=NOW)
    assert control.resolved is False
    assert control.emitted.startswith("appended:")
    rows = open_rows(tmp_path)
    assert [r["cls"] for r in rows] == [ALARM_CLASS]
    assert rows[0]["key"] == "lane=dev"
