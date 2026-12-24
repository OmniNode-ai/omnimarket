# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain for the lane work projection (OMN-26708).

Walks the chain the contract's ``golden_path`` declares: a transition receipt
arrives on the declared topic, the writer upserts its workflow row, and the row
leaves as a keyed snapshot delta on the declared exposures, a terminal row also on
the terminal one. The publisher and the database are doubles; whether a broker
and a Postgres accepted the bytes is the lab proof.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.nodes.node_projection_lane_work.contract_topics import (
    TOPIC_EXPOSURE_TERMINAL,
    TOPIC_EXPOSURE_WORKFLOW,
    TOPIC_LANE_WORK_TRANSITION,
    TOPIC_PROJECTION_APPLIED,
)
from omnimarket.nodes.node_projection_lane_work.handlers.handler_projection_lane_work import (
    HandlerProjectionLaneWork,
    LaneWorkProjectionWriter,
)
from tests.unit.nodes.node_lane_work_orchestrator.rig_lane_work import Rig
from tests.unit.nodes.node_projection_lane_work.receipts import handed_off_workflow
from tests.unit.nodes.node_projection_lane_work.test_lane_work_writer import _FakeDb

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_projection_lane_work/contract.yaml"
)


def _contract() -> dict[str, Any]:
    return dict(yaml.safe_load(CONTRACT.read_text()))


def test_hop1_the_contract_subscribes_to_the_transition_topic_and_names_its_producer() -> (
    None
):
    contract = _contract()
    assert contract["event_bus"]["subscribe_topics"] == [TOPIC_LANE_WORK_TRANSITION]
    produced = {e["topic"] for e in contract["externally_produced_topics"]}
    assert produced == {TOPIC_LANE_WORK_TRANSITION}


def test_hop2_the_pure_fold_renders_the_row_a_receipt_describes() -> None:
    result = HandlerProjectionLaneWork().handle(handed_off_workflow("b-2-1")[-1])
    assert result.rows[0]["terminal_kind"] == "handed_off"


def test_hop3_the_writer_republishes_the_row_and_the_terminal_declares_its_event() -> (
    None
):
    writer = LaneWorkProjectionWriter()
    cast(Any, writer)._db = _FakeDb()
    published: list[str] = []

    async def _capture(exposure: Any, **_kwargs: Any) -> bool:
        published.append(exposure.topic)
        return True

    async def _no_producer() -> None:
        return None

    cast(Any, writer).publish_snapshot_delta = _capture
    cast(Any, writer)._stop_producer = _no_producer
    for offset, receipt in enumerate(handed_off_workflow("b-2-1")):
        writer.project_request(
            ModelProjectionRequest(
                topic=TOPIC_LANE_WORK_TRANSITION,
                partition=0,
                offset=offset,
                has_coordinates=True,
                fallback_id=f"o{offset}",
                payload=receipt.model_dump(mode="json"),
            )
        )
    assert published.count(TOPIC_EXPOSURE_WORKFLOW) == 8
    assert published.count(TOPIC_EXPOSURE_TERMINAL) == 1
    assert _contract()["terminal_event"] == TOPIC_PROJECTION_APPLIED
    assert (
        _contract()["terminal_event"]
        == "onex.evt.omnimarket.projection-lane-work-applied.v1"
    )


def _walk_orchestrator_records(
    db: Any, drive: Callable[[Rig], None] | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fold every record the orchestrator publishes on the transition topic through
    the writer over ``db``; return each write's result and the topics published."""
    rig = Rig()
    if drive is None:
        rig.to_handed_off()
    else:
        drive(rig)
    records = [p for _, p in rig.orchestrator.journal.read("transition")]
    writer = LaneWorkProjectionWriter()
    cast(Any, writer)._db = db
    published: list[str] = []

    async def _capture(exposure: Any, **_kwargs: Any) -> bool:
        published.append(exposure.topic)
        return True

    async def _no_producer() -> None:
        return None

    cast(Any, writer).publish_snapshot_delta = _capture
    cast(Any, writer)._stop_producer = _no_producer
    written = [
        writer.project_request(
            ModelProjectionRequest(
                topic=TOPIC_LANE_WORK_TRANSITION,
                partition=0,
                offset=offset,
                has_coordinates=True,
                fallback_id=f"o{offset}",
                payload=payload,
            )
        )
        for offset, payload in enumerate(records)
    ]
    return written, published


def test_hop4_the_orchestrators_published_transition_records_become_rows() -> None:
    """Reducer event to projection row: what the orchestrator publishes on the
    transition topic (the whole record, receipt nested) is what the writer folds."""
    db = _FakeDb()
    written, published = _walk_orchestrator_records(db)
    assert [w["rows_upserted"] for w in written] == [1] * 8
    assert published.count(TOPIC_EXPOSURE_WORKFLOW) == 8
    assert published.count(TOPIC_EXPOSURE_TERMINAL) == 1
    # One row per workflow, holding the final state of the chain.
    assert len(db.table) == 1
    (row,) = db.table.values()
    assert row["terminal_kind"] == "handed_off"
    assert row["transitions_taken"] >= 1


class _NoWriteDb(_FakeDb):
    """The projection write hop removed: the upsert holds nothing."""

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if sql == module_upsert():
            return None
        return await super().fetchval(sql, *args)


def module_upsert() -> str:
    from omnimarket.nodes.node_projection_lane_work.handlers import (
        handler_projection_lane_work as module,
    )

    return str(module._UPSERT)


def test_hop4_control_without_the_write_hop_no_row_and_no_snapshot() -> None:
    """The falsifier of hop 4: with the write removed the chain yields no row,
    no snapshot delta and zero rows upserted, so hop 4 above cannot pass on it."""
    db = _NoWriteDb()
    written, published = _walk_orchestrator_records(db)
    assert [w["rows_upserted"] for w in written] == [0] * 8
    assert published == []
    assert db.table == {}


def test_hop4_a_never_started_worker_still_leaves_a_blocked_row() -> None:
    """The worker-never-started error path leaves a blocked row. The ledger records
    that workflow omninode-ai-omnimarket-7227-1 went from start to blocked
    worker_never_started."""
    record_count: list[int] = []

    def _drive_blocked(rig: Rig) -> None:
        rig.send("start", worker_tier="claude-medium")
        armed = rig.orchestrator.state_of(rig.workflow_id or "").armed_deadlines[
            "worker"
        ]
        rig.send("deadline_passed", deadline_id="worker", deadline_attempt=armed)
        assert rig.name == "blocked"
        assert [p["reason"] for _, p in rig.orchestrator.journal.read("terminal")] == [
            "worker_never_started"
        ]
        record_count.append(len(rig.orchestrator.journal.read("transition")))

    db = _FakeDb()
    written, published = _walk_orchestrator_records(db, drive=_drive_blocked)
    assert all(w["rows_upserted"] == 1 for w in written)
    assert len(written) == record_count[0] >= 2
    assert published.count(TOPIC_EXPOSURE_WORKFLOW) == record_count[0]
    assert published.count(TOPIC_EXPOSURE_TERMINAL) == 1
    assert len(db.table) == 1
    (row,) = db.table.values()
    assert row["state"] == "blocked"
    assert row["terminal_kind"] == "blocked"
