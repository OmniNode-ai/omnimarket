# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Friction replay scenario for the exception class host-swapping (OMN-19998).

Each recorded shape (fixtures/host_swapping_replay.json) goes through the detector and the actor against an
exception queue in a temporary directory. A host still over its swap bar leaves one open row that says the
admission refuses a direct pin to it; a host back under the bar resolves the row in code.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.host_swapping.detector import classify_block, read_swap_in
from omnimarket.handlers.host_swapping.exception_actor import ActorPorts, settle_case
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

RECORDED: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "host_swapping_replay.json").read_text(
        encoding="utf-8"
    )
)
SHAPES: list[dict[str, Any]] = RECORDED["shapes"]
NAMES = [s["name"] for s in SHAPES]
NOW = datetime(2026, 12, 9, 3, 25, tzinfo=UTC)
CLS = "host-swapping"


def shape(name: str) -> dict[str, Any]:
    return next(s for s in SHAPES if s["name"] == name)


def open_rows(state_dir: Path) -> list[dict[str, Any]]:
    queue = state_dir / "exception-queue"
    if not queue.exists():
        return []
    return (
        create_handler_exception_queue()
        .handle(ModelExceptionQueueRequest(queue, "orchestrator"))
        .rows
    )


def queue_the_shape(state_dir: Path, rec: dict[str, Any]) -> str:
    result = create_handler_exception_emit().handle(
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
            now="2026-12-09T03:20:00Z",
        )
    )
    assert result.status == "appended"
    return result.id


def ports(swap_in: float | None) -> ActorPorts:
    return ActorPorts(read_swap_in=lambda _host: swap_in)


@pytest.mark.parametrize("name", NAMES)
def test_host_swapping_replay_detector_recognises_the_shape(name: str) -> None:
    assert classify_block(shape(name)) == CLS


def test_host_swapping_replay_detector_ignores_another_class() -> None:
    assert (
        classify_block({"cls": "host-unreadable", "evidence": "UNREADABLE x"}) is None
    )


def test_host_swapping_replay_detector_reads_swap_in_from_the_evidence() -> None:
    assert read_swap_in(shape("h201-swap-in")["evidence"]) == 183000.0
    assert read_swap_in(shape("h105-memory-psi")["evidence"]) is None


def test_host_swapping_replay_a_host_still_paging_leaves_one_row_naming_the_refused_pin(
    tmp_path: Path,
) -> None:
    rec = shape("h201-swap-in")
    case_id = queue_the_shape(tmp_path, rec)
    first = settle_case(tmp_path, {**rec, "id": case_id}, ports(183000.0), now=NOW)
    assert first.resolved is False
    assert "refuses a direct pin" in first.how
    again = settle_case(tmp_path, {**rec, "id": case_id}, ports(183000.0), now=NOW)
    assert again.resolved is False
    rows = open_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["key"] == "h201"
    assert again.emitted.startswith("repeat:")


def test_host_swapping_replay_a_case_not_yet_queued_is_emitted_with_the_refused_pin(
    tmp_path: Path,
) -> None:
    done = settle_case(tmp_path, shape("h201-swap-in"), ports(183000.0), now=NOW)
    assert done.emitted.startswith("appended:")
    assert "refuses a direct pin" in open_rows(tmp_path)[0]["tried"]


def test_host_swapping_replay_a_recovered_host_resolves_the_row_in_code(
    tmp_path: Path,
) -> None:
    rec = shape("h201-swap-in")
    case_id = queue_the_shape(tmp_path, rec)
    assert [r["id"] for r in open_rows(tmp_path)] == [case_id]
    done = settle_case(tmp_path, {**rec, "id": case_id}, ports(150.0), now=NOW)
    assert done.resolved is True
    assert done.emitted == ""
    assert open_rows(tmp_path) == []


def test_host_swapping_replay_an_unread_host_stays_open_and_says_so(
    tmp_path: Path,
) -> None:
    rec = shape("h105-memory-psi")
    case_id = queue_the_shape(tmp_path, rec)
    done = settle_case(tmp_path, {**rec, "id": case_id}, ports(None), now=NOW)
    assert done.resolved is False
    assert "could not be read" in done.how
    assert len(open_rows(tmp_path)) == 1


def test_host_swapping_replay_a_decision_row_is_left_to_the_operator(
    tmp_path: Path,
) -> None:
    done = settle_case(
        tmp_path, {**shape("h201-swap-in"), "decision": True}, ports(150.0), now=NOW
    )
    assert done.resolved is False
    assert "decision" in done.how
