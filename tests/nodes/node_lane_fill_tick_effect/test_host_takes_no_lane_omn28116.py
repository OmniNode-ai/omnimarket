# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC15 (OMN-28116): a placement host that takes no lane for 30 minutes while lines wait raises one alarm that names it.

Every test runs ``main``, the CronJob's own entry, with the queue's store, the ledger read, the hosts, the runner and the
alarm delivery replaced by fakes. The hosts here are the replay of 2026-12-22: one host refused for every line while the
other ran lanes, and the hourly install probe that claimed the refused host all the same.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.models.lane_settlement import (
    ModelLaneHost,
    ModelLaneHosts,
    ModelLaneSettlement,
    ModelOpenClaim,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect import (
    runtime_lab_alarm_deliver as runtime_deliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers import (
    handler_lab_alarm_deliver_route as route,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    SETTINGS_KEY,
    LaneQueueInputError,
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    Placer,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
CONDITION = "lane_host_takes_no_lane_host-a"
OVERLAY_EXAMPLE = Path(route.__file__).resolve().parents[1] / "overlay.example.yaml"


class _Lab:
    """A lab of two hosts under its floor with one line that no host admits, a pass every ten minutes."""

    def __init__(self, tmp_path: Path) -> None:
        self.at = T0
        self.state = tmp_path / "state"
        self.plans = tmp_path / "plans"
        self.state.mkdir()
        self.plans.mkdir()
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: self.at, lease_ttl_seconds=600
        )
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
        self.claims = [_claim("q-old", "host-a", T0 - timedelta(minutes=5))]
        self.held: list[ModelOpenClaim] = []
        self.running = 3
        self.hosts_unread = False
        self.fail_delivery = False
        self.fake_delivery = True
        self.sent: list[ModelLabAlarmDeliveryRequest] = []

    def queue_line(self) -> None:
        self.queue.enqueue_documents(
            lane_queue.read_lines(
                "q-1\tOMN-1\tomnimarket\tlab\t-\tfix 1\\nticket-criteria: OMN-1\\n"
                "> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
            )
        )

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        # host-b takes a lane on every pass.
        claims = (*self.claims, _claim("q-other", "host-b", self.at))
        names = frozenset(f"r{i}" for i in range(self.running))
        names |= {claim.lane for claim in self.held}
        return ModelLaneRows(
            claimed=names,
            running=names,
            remote_claims=(*claims, *self.held),
            open_claims=tuple(self.held),
        )

    def _settle(self, lanes: ModelLaneRows, /) -> ModelLaneSettlement:
        return ModelLaneSettlement(live=len(lanes.running), running=lanes.running)

    def _placer(self, settings: lane_queue.ModelLaneQueueSettings, /) -> Placer:
        return lambda _line: (75, "no host admits the lane")

    def _hosts(self) -> ModelLaneHosts:
        if self.hosts_unread:
            raise LaneQueueInputError("lane-runs: no host table")
        return ModelLaneHosts(
            hosts=tuple(
                ModelLaneHost(name=n, targets=(n,)) for n in ("host-a", "host-b")
            )
        )

    def _deliver(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        if request.condition.startswith("lane_host_takes_no_lane"):
            self.sent.append(request)
            if self.fail_delivery:
                raise ValueError("no channel overlay")
        return ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=EnumDeliveryOutcome.DELIVERED,
            deliveries=(),
            cleared=(),
            retried=(),
            state_kept=True,
        )

    def run(self, minute: int) -> None:
        self.at = T0 + timedelta(minutes=minute)
        assert (
            main(
                [
                    *("--state-dir", str(self.state)),
                    *("--plans-today-dir", str(self.plans)),
                    *("--min-lanes", "30", "--max-lanes", "40"),
                ],
                store=self.store,
                environ={},
                read_lanes=self._read_lanes,
                settle_lanes=self._settle,
                make_placer=self._placer,
                now=lambda: self.at,
                deliver_alarm=self._deliver if self.fake_delivery else None,
                read_hosts=self._hosts,
            )
            == 0
        )

    def raised(self) -> list[ModelLabAlarmDeliveryRequest]:
        return [r for r in self.sent if r.outcome is EnumDeliveryCondition.ALARM]


def _claim(lane: str, host: str, at: datetime) -> ModelOpenClaim:
    return ModelOpenClaim(
        lane=lane, at=at, host=host, run=f"rlane-{lane}", ticket="OMN-1"
    )


@pytest.fixture
def lab(tmp_path: Path) -> _Lab:
    made = _Lab(tmp_path)
    made.queue_line()
    return made


def test_a_host_refused_for_every_line_is_alarmed_once_after_30_minutes(
    lab: _Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    for minute in (0, 10, 20):
        lab.run(minute)
    assert lab.raised() == []
    lab.run(30)
    assert [r.condition for r in lab.raised()] == [CONDITION]
    alarm = lab.raised()[0].alarms[0]
    assert alarm.subject == "host-a"
    assert "host-a has had no lane for 30 minutes" in alarm.detail
    assert "last lane 2026-12-22T19:55:00Z" in alarm.detail
    assert "host-b" not in alarm.detail
    assert "HOST-IDLE host-a has had no lane" in capsys.readouterr().out
    lab.run(40)
    lab.run(100)
    assert len(lab.raised()) == 1, "one alarm until the host takes a lane"


@pytest.mark.parametrize("lane", ["install-probe-1", "stall-host-drift-1"])
def test_a_lane_sent_past_the_refusal_is_no_lane_taken(lab: _Lab, lane: str) -> None:
    for minute in (0, 10, 20):
        lab.run(minute)
    lab.claims.append(_claim(lane, "host-a", T0 + timedelta(minutes=25)))
    lab.run(30)
    assert len(lab.raised()) == 1


def test_a_host_whose_lane_still_runs_is_not_idle(lab: _Lab) -> None:
    lab.held = [_claim("q-long", "host-a", T0 - timedelta(hours=2))]
    for minute in (0, 30, 60, 90):
        lab.run(minute)
    lab.held = []
    lab.run(100)
    assert lab.raised() == [], "the idle time counts from when the lane was last seen"
    lab.run(120)
    assert [r.condition for r in lab.raised()] == [CONDITION]


def test_a_lane_taken_ends_the_alarm_and_the_next_stop_raises_it_again(
    lab: _Lab,
) -> None:
    for minute in (0, 10, 20, 30):
        lab.run(minute)
    lab.claims.append(_claim("q-new", "host-a", T0 + timedelta(minutes=35)))
    lab.run(40)
    assert [(r.condition, r.outcome) for r in lab.sent][-1] == (
        CONDITION,
        EnumDeliveryCondition.OK,
    )
    lab.run(60)
    assert len(lab.raised()) == 1
    lab.run(70)
    assert len(lab.raised()) == 2


def test_a_host_is_not_alarmed_while_nothing_waits_or_the_lab_is_full(
    tmp_path: Path,
) -> None:
    quiet = _Lab(tmp_path)
    quiet.run(0)
    quiet.run(60)
    quiet.queue_line()
    quiet.run(70)
    assert quiet.raised() == [], "the idle time counts from when lines began to wait"
    quiet.running = 30
    quiet.run(110)
    assert quiet.raised() == []


def test_an_undelivered_alarm_is_sent_again(lab: _Lab) -> None:
    lab.fail_delivery = True
    for minute in (0, 10, 20, 30):
        lab.run(minute)
    lab.fail_delivery = False
    lab.run(40)
    lab.run(50)
    assert len(lab.raised()) == 2


def test_an_unread_host_table_is_named_and_alarms_nobody(
    lab: _Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.hosts_unread = True
    for minute in (0, 30, 60):
        lab.run(minute)
    assert lab.raised() == []
    assert "UNREAD lane-hosts" in capsys.readouterr().out


def test_the_alarm_is_delivered_with_no_state_root_declared(
    lab: _Lab,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The pod declares no ONEX_STATE_DIR: the delivery keeps its state under the pass's own --state-dir."""
    channel = InMemoryAlarmChannel()
    overlay = yaml.safe_load(OVERLAY_EXAMPLE.read_text(encoding="utf-8"))
    overlay.pop("post_policy", None)
    overlay.pop("post_policy_state_path", None)
    overlay.pop("placement_outage", None)
    overlay["backend"] = "runtime"
    overlay["ledger"]["dedupe_reader"] = ""
    overlay["ledger"]["workspace_root"] = str(tmp_path)
    monkeypatch.setattr(
        route, "load_overlay", lambda: ModelDeliveryOverlay.model_validate(overlay)
    )
    monkeypatch.setattr(runtime_deliver, "ChannelFromSlackApi", lambda _t: channel)
    monkeypatch.setattr(runtime_deliver, "BusLedger", lambda *_a: InMemoryAlarmLedger())
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    monkeypatch.delenv("ONEX_STATE_ROOT", raising=False)
    lab.fake_delivery = False
    for minute in (0, 10, 20, 30):
        lab.run(minute)
    out = capsys.readouterr().out
    assert "HOST-IDLE host-a has had no lane" in out
    assert "undelivered" not in out
    assert (lab.state / "lab-alarm" / "delivery-state.json").is_file()
