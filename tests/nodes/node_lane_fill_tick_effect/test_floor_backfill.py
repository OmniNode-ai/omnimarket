# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC5 (OMN-28003): a pass under the floor with nothing queued derives lines from the Linear snapshot, and a count still
under the floor after two passes raises one delivered alarm.

Every test runs ``main``, the CronJob's own entry, with the queue's store, the ledger read, the runner and the alarm
delivery replaced by fakes, so the backfill compute, the queue's intake and the node's own state are the ones that run.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.models.lane_settlement import ModelLaneSettlement
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    SETTINGS_KEY,
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    Placer,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import (
    LAST_RUN_FILE,
    main,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 22, 2, 0, tzinfo=UTC)
OPERATOR = "operator-id"
SITE = "fix-site: omnimarket@dev:src/omnimarket/__init__.py"


def _issue(number: int, **changes: Any) -> dict[str, Any]:
    issue: dict[str, Any] = {
        "id": f"OMN-{number}",
        "title": f"change number {number}",
        "status": "Todo",
        "statusType": "unstarted",
        "assignee": OPERATOR,
        "description": f"{SITE}\n\n- [ ] AC1: the change does its thing -- falsifier: pytest",
        "project": "p",
        "children": [],
        "updatedAt": "2026-12-21T00:00:00.000Z",
    }
    issue.update(changes)
    return issue


def _delivered(
    request: ModelLabAlarmDeliveryRequest,
) -> ModelLabAlarmDeliveryResult:
    return ModelLabAlarmDeliveryResult(
        correlation_id=request.correlation_id,
        condition=request.condition,
        outcome=EnumDeliveryOutcome.DELIVERED,
        deliveries=(),
        cleared=(),
        retried=(),
        state_kept=True,
    )


class _Lab:
    def __init__(
        self,
        tmp_path: Path,
        issues: list[dict[str, Any]] | None = None,
        *,
        running: int = 0,
        claimed_tickets: tuple[str, ...] = (),
        queued: str = "",
    ) -> None:
        self.state = tmp_path / "state"
        self.state.mkdir(exist_ok=True)
        self.plans = tmp_path / "plans"
        self.plans.mkdir(exist_ok=True)
        if issues is not None:
            self.write_snapshot(issues)
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: T0, lease_ttl_seconds=600
        )
        if queued:
            self.queue.enqueue_documents(lane_queue.read_lines(queued))
        self.queue.put_document(
            SETTINGS_KEY,
            lane_queue.ModelLaneQueueSettings(
                max_running_lanes=40,
                runner="/opt/runner.py",
                place_flags=("--flag",),
                secret_folder="/folder",
                secret_names=(),
            ).model_dump_json(),
        )
        self.running = running
        self.claimed_tickets = claimed_tickets
        self.environ: dict[str, str] = {}
        self.sent: list[str] = []
        self.alarms: list[ModelLabAlarmDeliveryRequest] = []
        self.fail_delivery = False

    def write_snapshot(
        self, issues: list[dict[str, Any]], *, age: timedelta = timedelta(minutes=5)
    ) -> Path:
        path = self.plans / "linear-2026-12-22.json"
        path.write_text(
            json.dumps({"operator": OPERATOR, "issues": issues}), encoding="utf-8"
        )
        stamp = (T0 - age).timestamp()
        os.utime(path, (stamp, stamp))
        return path

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        names = frozenset(f"r{i}" for i in range(self.running))
        extra: dict[str, Any] = {}
        if self.claimed_tickets:
            extra["claimed_tickets"] = frozenset(self.claimed_tickets)
        return ModelLaneRows(claimed=names, running=names, **extra)

    def _settle_lanes(self, lanes: ModelLaneRows, /) -> ModelLaneSettlement:
        """Every lane the rows name is alive on its host."""
        return ModelLaneSettlement(live=len(lanes.running), running=lanes.running)

    def _make_placer(self, settings: lane_queue.ModelLaneQueueSettings, /) -> Placer:
        def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            self.sent.append(line.lane)
            return 0, f"PLACED lane={line.lane}"

        return place

    def _deliver(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        self.alarms.append(request)
        if self.fail_delivery:
            raise ValueError("no channel overlay")
        return _delivered(request)

    def run(self, floor: int = 30, *flags: str, deliver: bool = True) -> int:
        extra: dict[str, Any] = {"deliver_alarm": self._deliver} if deliver else {}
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
            **extra,
        )

    def kept(self) -> dict[str, Any]:
        return dict(json.loads((self.state / LAST_RUN_FILE).read_text())["result"])

    def lanes(self) -> list[str]:
        return list(self.queue.rows())

    def raised(self) -> list[ModelLabAlarmDeliveryRequest]:
        return [a for a in self.alarms if a.outcome is EnumDeliveryCondition.ALARM]


def test_an_empty_queue_under_the_floor_stores_lines_from_the_snapshot(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, [_issue(9001), _issue(9002, assignee="")])
    assert lab.run(deliver=False) == 0
    assert sorted(lab.lanes()) == ["q-sprint-omn-9001", "q-sprint-omn-9002"]
    text = lab.queue.document("q-sprint-omn-9001") or ""
    accepted, refused = lane_queue.split_lines(text, require_read_at=True)
    assert list(accepted) == ["q-sprint-omn-9001"]
    assert refused == ()
    line = lane_queue.parse_line(text)
    assert line.repo == "omnimarket"
    assert SITE in line.brief
    assert "ticket-criteria: OMN-9001\n> AC1: the change does its thing" in line.brief
    assert "proves: AC1" in line.brief
    out = capsys.readouterr().out
    assert "BACKFILL stored=2 lanes=q-sprint-omn-9001,q-sprint-omn-9002" in out
    assert "QUEUE-EMPTY" not in out


def test_the_next_pass_sends_the_stored_lines(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, [_issue(9001)])
    assert lab.run() == 0
    assert lab.sent == []
    assert lab.run() == 0
    assert lab.sent == ["q-sprint-omn-9001"]


def test_only_open_unclaimed_unqueued_tickets_of_the_operator_or_nobody(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = [
        _issue(9001),
        _issue(9002, assignee="someone-else"),
        _issue(9003, statusType="completed", status="Done"),
        _issue(9004, statusType="canceled", status="Canceled"),
        _issue(9005, children=["OMN-9006"]),
        _issue(9007),
        _issue(9008),
        _issue(9009, description="- [ ] AC1: no site declared -- falsifier: pytest"),
        _issue(9010, description=f"{SITE}\nno criteria"),
        _issue(
            9011, description=f"{SITE}\n- [x] AC1: already met -- falsifier: pytest"
        ),
    ]
    queued = (
        "old-name\tOMN-9008\tomnimarket\tlab\t-\tfix it\\nticket-criteria: OMN-9008\\n"
        "> AC1: c -- falsifier: pytest\\nproves: AC1\tsonnet\n"
    )
    lab = _Lab(tmp_path, issues, claimed_tickets=("OMN-9007",), queued=queued)
    assert lab.queue.lease("old-name", "p")
    assert lab.queue.complete("old-name", "p")
    assert lab.run() == 0
    assert [n for n in lab.lanes() if n != "old-name"] == ["q-sprint-omn-9001"]
    floor = lab.kept()["floor"]
    assert floor["skipped"] == {
        "already-queued": 1,
        "collaborator": 1,
        "live-claim": 1,
        "needs-criteria": 2,
        "needs-site": 1,
        "umbrella": 1,
    }


def test_no_more_lines_are_stored_than_the_count_is_short(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, [_issue(n) for n in range(9001, 9006)], running=28)
    assert lab.run() == 0
    assert len(lab.lanes()) == 2


def test_started_tickets_are_derived_before_the_backlog(tmp_path: Path) -> None:
    lab = _Lab(
        tmp_path,
        [
            _issue(9001, statusType="backlog", status="Backlog"),
            _issue(9002, statusType="started", status="In Progress"),
        ],
        running=29,
    )
    assert lab.run() == 0
    assert lab.lanes() == ["q-sprint-omn-9002"]


def test_a_line_the_intake_refuses_is_not_stored(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, [_issue(17427), _issue(9002)])
    assert lab.run() == 0
    assert lab.lanes() == ["q-sprint-omn-9002"]
    assert lab.kept()["floor"]["skipped"] == {"intake-refused": 1}


def test_no_line_is_derived_while_a_line_is_still_queued(tmp_path: Path) -> None:
    queued = (
        "q-1\tOMN-1\tomnimarket\tlab\t-\tfix 1\\nticket-criteria: OMN-1\\n"
        "> AC1: c -- falsifier: pytest\\nproves: AC1\tsonnet\n"
    )
    lab = _Lab(tmp_path, [_issue(9001)], queued=queued)
    started = tmp_path / "started"
    started.write_text(f"{int((T0 - timedelta(hours=1)).timestamp())}\n")
    assert lab.run(30, "--started-at-file", str(started)) == 0
    assert lab.sent == []
    assert lab.lanes() == ["q-1"]


def test_two_passes_under_the_floor_raise_one_delivered_alarm(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, running=3)
    assert lab.run() == 0
    assert lab.raised() == []
    assert lab.run() == 0
    assert len(lab.raised()) == 1
    assert lab.run() == 0
    assert lab.run() == 0
    assert len(lab.raised()) == 1
    alarm = lab.raised()[0].alarms[0]
    assert "count=3" in alarm.detail
    assert "floor=30" in alarm.detail
    assert "linear-snapshot" in alarm.detail
    assert "pr-watcher" in alarm.detail
    out = capsys.readouterr().out
    assert "ALARM delivered" in out
    assert "UNREAD linear-snapshot" in out


def test_reaching_the_floor_ends_the_episode_so_the_next_one_alarms_again(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, running=3)
    lab.run()
    lab.run()
    lab.running = 30
    assert lab.run() == 0
    assert [a.outcome for a in lab.alarms][-1] is EnumDeliveryCondition.OK
    lab.running = 3
    lab.run()
    assert len(lab.raised()) == 1
    lab.run()
    assert len(lab.raised()) == 2


def test_an_undelivered_alarm_is_said_and_tried_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, running=3)
    lab.fail_delivery = True
    lab.run()
    assert lab.run() == 0
    assert "ALARM-UNDELIVERED" in capsys.readouterr().out
    lab.fail_delivery = False
    assert lab.run() == 0
    assert "ALARM delivered" in capsys.readouterr().out
    lab.run()
    assert len(lab.raised()) == 2


def test_a_stale_snapshot_is_an_unread_source(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    lab.write_snapshot([_issue(9001)], age=timedelta(days=4))
    assert lab.run() == 0
    assert lab.lanes() == []
    unread = lab.kept()["floor"]["unread"]
    assert any(u.startswith("linear-snapshot: stale") for u in unread)


def test_a_snapshot_directory_flag_is_read_in_place_of_plans_today(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    other = tmp_path / "registry-plans"
    other.mkdir()
    lab.plans, plans = other, lab.plans
    lab.write_snapshot([_issue(9001)])
    lab.plans = plans
    assert lab.run(30, "--snapshot-dir", str(other)) == 0
    assert lab.lanes() == ["q-sprint-omn-9001"]


def test_a_dry_run_derives_nothing_and_counts_no_pass(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, [_issue(9001)])
    assert lab.run(30, "--dry-run") == 0
    assert lab.run(30, "--dry-run") == 0
    assert lab.lanes() == []
    assert lab.alarms == []


_WAITING = (
    "q-held\tOMN-9001\tomnimarket\tlab\t-\tfix 1\\nticket-criteria: OMN-9001\\n"
    "> AC1: c -- falsifier: pytest\\nproves: AC1\tsonnet\n"
)


def _refusing(settings: lane_queue.ModelLaneQueueSettings, /) -> Placer:
    """A site that takes no line: every placement finds no host."""

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        return 75, "every host is over the load bar"

    return place


def test_a_pass_derives_with_unplaced_lines_waiting(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, [_issue(9001), _issue(9002)], queued=_WAITING)
    lab._make_placer = _refusing  # type: ignore[method-assign]
    started = tmp_path / "started"
    started.write_text(f"{int((T0 - timedelta(minutes=1)).timestamp())}\n")
    assert lab.run(30, "--started-at-file", str(started)) == 0
    assert "q-held" in lab.queue.pending()
    assert sorted(lab.lanes()) == ["q-held", "q-sprint-omn-9002"]
    assert lab.kept()["floor"]["skipped"] == {"already-queued": 1}


def test_a_derived_line_proves_only_lane_provable_labels(tmp_path: Path) -> None:
    description = (
        f"{SITE}\n\n"
        "- [ ] AC1: the change does its thing -- falsifier: uv run pytest tests/test_x.py\n"
        "- [ ] AC2: a person reads it -- falsifier: the operator reads the page\n"
        "- [ ] AC3: integrated: the job runs on the lab -- falsifier: uv run pytest tests/test_x.py"
    )
    lab = _Lab(tmp_path, [_issue(9001, description=description)])
    assert lab.run() == 0
    line = lane_queue.parse_line(lab.queue.document("q-sprint-omn-9001") or "")
    assert "proves: AC1\n" in f"{line.brief}\n"
    assert "> AC2: a person reads it" in line.brief


def test_no_line_is_derived_when_no_criterion_is_lane_provable(tmp_path: Path) -> None:
    description = f"{SITE}\n\n- [ ] AC1: seen -- falsifier: the operator reads the page"
    lab = _Lab(tmp_path, [_issue(9001, description=description)])
    assert lab.run() == 0
    assert lab.lanes() == []
    assert lab.kept()["floor"]["skipped"] == {"needs-criteria": 1}
