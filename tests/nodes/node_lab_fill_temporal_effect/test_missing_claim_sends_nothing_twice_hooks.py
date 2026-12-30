# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: each hook of a held or closed send is wired at its real entry point.

The plan verb owes a held send its status row, the place verb clears it once the ledger took it, and the waiting report
lists a send the pass closed. Each test fails when its hook is left out.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    _plan_after,
    _run,
    _status_writer,
)
from tests.nodes.node_lane_fill_tick_effect.test_held_job_is_reported_until_settled import (
    _World,
)
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import T0

pytestmark = pytest.mark.unit


def test_missing_claim_sends_nothing_twice_the_plan_verb_owes_the_held_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan, _store = _plan_after(tmp_path, capsys, [])
    (row,) = [each for each in plan.status_rows if "state=queue-held" in each]
    assert " | lane=q-a | " in row
    assert " | transition=q-a/1/held | " in row


def test_missing_claim_sends_nothing_twice_the_place_verb_clears_the_accepted_row(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan, store = _plan_after(tmp_path, capsys, [])
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )
    assert (queue.row("q-a") or {}).get("owed")
    written, env = _status_writer(tmp_path)
    nothing_to_place = plan.model_copy(update={"take": (), "leased": 0})
    monkeypatch.setattr("sys.stdin", io.StringIO(nothing_to_place.model_dump_json()))
    code = _run(["queue-place", "--registry-root", str(tmp_path)], store, env)
    assert code == 0, capsys.readouterr().err
    assert "transition=q-a/1/held" in written.read_text(encoding="utf-8")
    assert not (queue.row("q-a") or {}).get("owed")


def test_missing_claim_sends_nothing_twice_the_report_lists_a_closed_send(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path, answers=True)
    world.run(0)
    stamp = (T0 + timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    said = "REFUSED SITE-UNDECLARED the line"
    world.rows.write_text(
        json.dumps(
            [
                {
                    "row_type": "STATUS",
                    "row_lane": "q-1",
                    "raw_row": (
                        f"{stamp} | STATUS | lane=q-1 | status=intake-refused"
                        f" | exit=2 | host=none | {said}"
                    ),
                }
            ]
        ),
        encoding="utf-8",
    )
    # The reading of this pass reaches the refusal, the next one reads the whole send again, the third acts on it.
    world.run(1200)
    world.run(1800)
    world.run(2400)
    assert (world.lab.queue.row("q-1") or {})["state"] == "refused"
    messages = "\n".join(world.ledger.messages())
    assert "q-1" in messages
    assert said in messages
