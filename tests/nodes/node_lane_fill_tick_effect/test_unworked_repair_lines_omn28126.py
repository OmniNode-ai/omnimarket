# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC8 (OMN-28126): an unworked red or conflicted handed-off change gets one repair line for each head.

The notice is a row the landing controller wrote (its host login and bus cells dropped). The tick tests run ``main``,
the CronJob's own entry, with the queue's store, the ledger reads, the runner and the alarm delivery replaced by
fakes; the watcher state, the ticket snapshot and the clone are real files.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.unworked_repair import (
    ModelUnworkedRepairPlan,
    ModelUnworkedRepairPlanRequest,
    ModelUnworkedRepairSettings,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from omnimarket.nodes.node_unworked_repair_line_compute.handlers.handler_unworked_repair_line import (
    HandlerUnworkedRepairLine,
)
from tests.nodes.node_lane_fill_tick_effect import (
    test_open_change_lines_omn28003 as open_change_lines,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import T0, _issue, _Lab

pytestmark = pytest.mark.unit

# The fixture of a clone with an origin/dev.
home = open_change_lines.home
_change = open_change_lines._change
_head = open_change_lines._head

RECORDED = "2026-12-24T21:14:18Z | MSG | from=landing-controller | id=2026-12-24T21:14:18Z-landing-controller | to=orchestrator-31d9-swarm | ticket=OMN-19998 | pr=omnimarket#8879 | head=21a8260ceec20e0d3844d7e4cf3a2483da54cc4f | gate=UNWORKED | handoff-lane=buildprov-1720 | kind=gate | reason=external_blocker | age_min=65 | omnimarket#8879 at head 21a8260ceec20e0d3844d7e4cf3a2483da54cc4f, handed to the landing controller by buildprov-1720, is held at gate UNWORKED: no fix worker for 65 minutes (bound 60), reason external_blocker"
RECORDED_PR = "omnimarket#8879"
RECORDED_HEAD = "21a8260ceec20e0d3844d7e4cf3a2483da54cc4f"


def _notice(pr: str, head: str, reason: str = "external_blocker") -> str:
    """The recorded row, told of another change."""
    return (
        RECORDED.replace(f"pr={RECORDED_PR}", f"pr={pr}")
        .replace(f"head={RECORDED_HEAD}", f"head={head}")
        .replace("reason=external_blocker |", f"reason={reason} |")
    )


def _plan(
    notices: tuple[str, ...], record: dict[str, Any], **kwargs: Any
) -> ModelUnworkedRepairPlan:
    return HandlerUnworkedRepairLine().handle(
        ModelUnworkedRepairPlanRequest(
            notices=notices,
            changes={RECORDED_PR: record},
            operator_login="op-login",
            operator_assignee="op-id",
            issues=({"id": "OMN-9001", "statusType": "started"},),
            settings=ModelUnworkedRepairSettings.model_validate(
                load_packaged_contract_section(
                    "node_unworked_repair_line_compute", "unworked_repair"
                )
            ),
            **kwargs,
        )
    )


def _record(**changed: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"ticket": "OMN-9001", **changed}
    return _change(8879, args.pop("head", RECORDED_HEAD), **args)[1]


def test_the_recorded_notice_gives_one_repair_naming_the_refusing_check() -> None:
    plan = _plan((RECORDED,), _record())
    assert [r.lane for r in plan.repairs] == ["q-pr-omnimarket-8879-21a8260c"]
    repair = plan.repairs[0]
    assert repair.ref == RECORDED_PR
    assert repair.failing == ("Tests (Split 1/2)",)
    assert repair.reason == "external_blocker"
    assert repair.handoff_lane == "buildprov-1720"


@pytest.mark.parametrize(
    ("notice_reason", "changed", "skip"),
    [
        ("goal_paused", {}, "reason-goal_paused"),
        ("external_blocker", {"draft": True, "cls": "held-excluded"}, "draft"),
        ("external_blocker", {"cls": "held-excluded"}, "held"),
        ("external_blocker", {"head": "0" * 40}, "head-moved"),
        ("external_blocker", {"conclusion": "cancelled"}, "no-refusing-check"),
    ],
)
def test_a_notice_that_gives_no_repair(
    notice_reason: str, changed: dict[str, Any], skip: str
) -> None:
    notice = _notice(RECORDED_PR, RECORDED_HEAD, notice_reason)
    plan = _plan((notice,), _record(**changed))
    assert plan.repairs == ()
    assert plan.skipped == {skip: 1}


# AC11. Every no-worker reason the landing controller can write, spelled here because its repository is not this one:
# its no-worker reason enum, and the "conflicting" it writes for a conflicted head.
WAITING_REASONS = (
    "goal_paused",
    "collaborator",
    "draft",
    "owned",
    "held",
    "pool_full",
    "repo_pool_full",
)
REPAIR_LINE_REASONS = (
    "bus_owned",
    "cause_owned",
    "conflicting",
    "controller_action",
    "degraded",
    "dispatch_not_started",
    "escalation_exhausted",
    "external_blocker",
    "fix_settle",
    "fixer_hold",
    "gated",
    "head_cap",
    "lease_window",
    "liveness",
    "load_paused",
    "no_attempt",
    "no_engine",
    "no_result",
    "no_worker_can_fix",
    "not_dispatched",
    "not_evaluated",
    "worker_gated",
)


@pytest.mark.parametrize("reason", [*REPAIR_LINE_REASONS, "a_reason_never_listed"])
def test_a_reason_that_is_not_a_waiting_reason_gives_a_repair(reason: str) -> None:
    notice = _notice(RECORDED_PR, RECORDED_HEAD, reason)
    plan = _plan((notice,), _record())
    assert [r.reason for r in plan.repairs] == [reason], plan.skipped


@pytest.mark.parametrize("reason", WAITING_REASONS)
def test_a_waiting_reason_gives_no_repair(reason: str) -> None:
    plan = _plan((_notice(RECORDED_PR, RECORDED_HEAD, reason),), _record())
    assert plan.repairs == ()
    assert plan.skipped == {f"reason-{reason}": 1}


def test_the_contract_declares_every_controller_reason_once() -> None:
    section = load_packaged_contract_section(
        "node_unworked_repair_line_compute", "unworked_repair"
    )
    assert sorted(section["waiting_reasons"]) == sorted(WAITING_REASONS)
    assert sorted(section["repair_line_reasons"]) == sorted(REPAIR_LINE_REASONS)


def test_the_newest_notice_of_a_change_decides() -> None:
    later = _notice(RECORDED_PR, RECORDED_HEAD, "goal_paused").replace(
        "2026-12-24T21:14:18Z", "2026-12-24T22:00:00Z"
    )
    assert _plan((later, RECORDED), _record()).repairs == ()


def test_a_change_and_head_the_queue_names_gets_no_second_repair() -> None:
    first = _plan((RECORDED,), _record()).repairs[0]
    again = _plan((RECORDED,), _record(), queued_lanes=(first.lane,))
    assert again.repairs == ()
    assert again.skipped == {"queued": 1}


class _NoticeLab(_Lab):
    notices: tuple[str, ...] = ()

    def _read_notices(self, since: datetime, left_s: float, /) -> Sequence[str]:
        return self.notices

    def run(self, floor: int = 30, *flags: str, deliver: bool = True) -> int:
        return main(
            [
                "--state-dir",
                str(self.state),
                "--plans-today-dir",
                str(self.plans),
                "--min-lanes",
                str(floor),
                "--max-lanes",
                "40",
                *flags,
            ],
            store=self.store,
            environ=self.environ,
            read_lanes=self._read_lanes,
            settle_lanes=self._settle_lanes,
            make_placer=self._make_placer,
            now=lambda: T0,
            deliver_alarm=self._deliver,
            read_notices=self._read_notices,
        )


def test_a_tick_with_a_notice_stores_one_line_and_the_next_tick_adds_nothing(
    tmp_path: Path,
    home: Path,
) -> None:
    head = _head(home, "OMN-9001")
    # Read "pending", so the open-change source passes it over: only the notice names it.
    ref, record = _change(1, head, ticket="OMN-9001", cls="pending")
    lab = _NoticeLab(tmp_path, [_issue(9001)], running=30)
    watcher = tmp_path / "watcher.json"
    watcher.write_text(
        json.dumps({"operator": "op-login", "prs": {ref: record}}), encoding="utf-8"
    )
    lab.environ = {
        "OMNI_HOME": str(home),
        "ONEX_PR_WATCHER_STATE": str(watcher),
        "ONEX_UMBRELLA_TICKETS": "OMN-17427",
    }
    lab.notices = (_notice(ref, head),)
    lane = f"q-pr-omnimarket-1-{head[:8]}"

    assert lab.run() == 0
    assert lab.lanes() == [lane], lab.kept()["floor"]
    line = lane_queue.parse_line(lab.queue.document(lane) or "")
    assert "continues-pr=omnimarket#1" in line.brief
    assert "Failing checks: Tests (Split 1/2)" in line.brief
    assert "reason external_blocker, handed off by buildprov-1720" in line.brief

    assert lab.run() == 0
    assert lab.lanes() == [lane]
    assert lab.kept()["floor"]["stored"] == []
    assert lab.kept()["floor"]["skipped"]["open-unworked-queued"] == 1
