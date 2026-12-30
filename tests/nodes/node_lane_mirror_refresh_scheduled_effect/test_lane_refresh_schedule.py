# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tick-driven lab lane refresh: window, one per day, missed-run recovery, retries, ground-state line (OMN-17541)."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.handlers.handler_lane_ground_state_line import (
    HandlerLaneGroundStateLine,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.handlers.handler_lane_refresh_schedule import (
    HandlerLaneRefreshSchedule,
    HandlerLaneRefreshTick,
    load_schedule,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh import (
    EnumReceiptState,
    EnumRefreshDecision,
    ModelLaneReceipt,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh_tick_request import (
    ModelLaneGroundStateRequest,
    ModelLaneRefreshDecisionRequest,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
NODE_DIR = REPO / "src/omnimarket/nodes/node_lane_mirror_refresh_scheduled_effect"
LANE = "shared"
DAY = datetime(2026, 12, 13, tzinfo=UTC)
BEFORE = DAY.replace(hour=6, minute=0)
OPEN = DAY.replace(hour=6, minute=31)
CLOSED = DAY.replace(hour=8, minute=30)


def receipt(
    state: EnumReceiptState,
    *,
    attempt: int = 1,
    reason: str = "",
    ended_at: datetime | None = OPEN,
    identity: str = "a" * 40,
) -> ModelLaneReceipt:
    return ModelLaneReceipt(
        lane_id=LANE,
        identity_hash=identity,
        attempt=attempt,
        state=state,
        reason=reason,
        ended_at=ended_at,
    )


def decide(
    handler: HandlerLaneRefreshSchedule,
    now: datetime,
    *receipts: ModelLaneReceipt,
) -> EnumRefreshDecision:
    return handler.handle(
        ModelLaneRefreshDecisionRequest(lane_id=LANE, now=now, receipts=receipts)
    ).decision


def test_schedule_is_read_from_the_contract() -> None:
    sch = load_schedule()
    raw = yaml.safe_load((NODE_DIR / "contract.yaml").read_text("utf-8"))["schedule"]
    assert raw["window_local"] == "06:30-08:00"
    assert sch.min_interval_hours == 20
    assert sch.retry_max_attempts == 5


def test_no_env_var_can_set_the_window_or_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "SCHEDULE_WINDOW_LOCAL",
        "WINDOW_LOCAL",
        "MIN_INTERVAL_HOURS",
        "SCHEDULE_MIN_INTERVAL_HOURS",
    ):
        monkeypatch.setenv(name, "00:00-23:59" if "WINDOW" in name else "1")
    sch = load_schedule()
    assert sch.window_start.isoformat() == "06:30:00"
    assert sch.min_interval_hours == 20
    for path in (NODE_DIR).rglob("*.py"):
        tree = ast.parse(path.read_text("utf-8"))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        assert "environ" not in names | attrs, path
        assert "getenv" not in attrs, path


def test_contract_subscribes_to_the_existing_tick_and_declares_no_scheduler() -> None:
    text = (NODE_DIR / "contract.yaml").read_text("utf-8")
    contract = yaml.safe_load(text)
    assert contract["event_bus"]["subscribe_topics"] == [
        "onex.intent.platform.runtime-tick.v1"
    ]
    assert contract["event_bus"]["publish_topics"] == [
        "onex.cmd.omnibase-infra.lane-mirror-refresh.v1"
    ]
    assert "CronJob" not in "".join(
        p.read_text("utf-8") for p in NODE_DIR.rglob("*.py")
    )


def test_node_never_writes_the_staging_pin() -> None:
    for path in NODE_DIR.rglob("*.py"):
        text = path.read_text("utf-8").lower()
        assert "staging_pin" not in text, path
        assert "staging-pin" not in text, path


def test_waits_before_the_window_opens() -> None:
    assert (
        decide(HandlerLaneRefreshSchedule(), BEFORE) is EnumRefreshDecision.WAIT_WINDOW
    )


def test_many_ticks_across_one_window_emit_exactly_one_command() -> None:
    handler = HandlerLaneRefreshSchedule()
    fired = []
    now = BEFORE
    while now < DAY.replace(hour=8, minute=0):
        d = handler.handle(
            ModelLaneRefreshDecisionRequest(lane_id=LANE, now=now, receipts=())
        )
        if d.command:
            fired.append(d.command)
        now += timedelta(seconds=1)
    assert len(fired) == 1
    assert fired[0].key == (LANE, "2026-12-13", "schedule")
    assert not hasattr(fired[0], "identity_hash")


def test_runtime_outage_across_the_window_gives_one_late_fire_on_return() -> None:
    # The runtime was down for the whole window; a fresh handler (no memory) returns at 09:15.
    late = DAY.replace(hour=9, minute=15)
    returned = HandlerLaneRefreshSchedule()
    first = returned.handle(
        ModelLaneRefreshDecisionRequest(lane_id=LANE, now=late, receipts=())
    )
    second = returned.handle(
        ModelLaneRefreshDecisionRequest(
            lane_id=LANE, now=late + timedelta(seconds=1), receipts=()
        )
    )
    assert first.decision is EnumRefreshDecision.FIRE
    assert second.decision is EnumRefreshDecision.ALREADY_EMITTED


def test_tick_handler_reads_receipts_from_the_projection_route_not_memory() -> None:
    calls: list[str] = []

    def projection(lane: str) -> tuple[ModelLaneReceipt, ...]:
        calls.append(lane)
        return (receipt(EnumReceiptState.GATED_OK),)

    handler = HandlerLaneRefreshTick(lane_id=LANE, read_receipts=projection)
    tick = ModelRuntimeTick(
        tick_id=uuid4(),
        now=OPEN + timedelta(minutes=5),
        scheduled_at=OPEN + timedelta(minutes=5),
        sequence_number=1,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )
    assert handler.handle(tick) is None
    assert calls == [LANE]


@pytest.mark.parametrize("state", [EnumReceiptState.GATED_OK, EnumReceiptState.NO_MOVE])
def test_a_terminal_receipt_inside_the_day_ends_the_day(
    state: EnumReceiptState,
) -> None:
    assert (
        decide(HandlerLaneRefreshSchedule(), CLOSED, receipt(state))
        is EnumRefreshDecision.DONE_TODAY
    )


def test_a_receipt_from_yesterday_does_not_end_today() -> None:
    old = receipt(EnumReceiptState.GATED_OK, ended_at=OPEN - timedelta(days=1))
    assert decide(HandlerLaneRefreshSchedule(), OPEN, old) is EnumRefreshDecision.FIRE


def test_transient_blocked_backs_off_then_retries_up_to_five_attempts() -> None:
    handler = HandlerLaneRefreshSchedule()
    ended = OPEN
    blocked = receipt(EnumReceiptState.BLOCKED, reason="LEASE_HELD", ended_at=ended)
    assert (
        decide(handler, ended + timedelta(seconds=30), blocked)
        is EnumRefreshDecision.WAIT_BACKOFF
    )
    retry_count = 0
    for attempt in range(1, 6):
        blocked = receipt(
            EnumReceiptState.BLOCKED,
            attempt=attempt,
            reason="REGISTRY_UNREACHABLE",
            ended_at=ended,
        )
        d = handler.handle(
            ModelLaneRefreshDecisionRequest(
                lane_id=LANE,
                now=ended + timedelta(seconds=60 * 2 ** (attempt - 1)),
                receipts=(blocked,),
            )
        )
        if attempt < 5:
            assert d.decision is EnumRefreshDecision.FIRE
            assert d.command is not None
            assert d.command.attempt == attempt + 1
            retry_count += 1
        else:
            assert d.decision is EnumRefreshDecision.RETRIES_EXHAUSTED
    assert retry_count == 4


def test_retry_is_capped_at_the_window() -> None:
    blocked = receipt(
        EnumReceiptState.BLOCKED,
        reason="LEASE_HELD",
        ended_at=DAY.replace(hour=7, minute=59),
    )
    assert (
        decide(HandlerLaneRefreshSchedule(), CLOSED, blocked)
        is EnumRefreshDecision.RETRY_WINDOW_CLOSED
    )


def test_gate_failed_does_not_auto_retry() -> None:
    gf = receipt(EnumReceiptState.GATE_FAILED, ended_at=OPEN)
    assert (
        decide(HandlerLaneRefreshSchedule(), OPEN + timedelta(hours=1), gf)
        is EnumRefreshDecision.NO_RETRY_GATE_FAILED
    )


def test_failed_dirty_does_not_retry_and_alerts() -> None:
    handler = HandlerLaneRefreshSchedule()
    d = handler.handle(
        ModelLaneRefreshDecisionRequest(
            lane_id=LANE,
            now=OPEN + timedelta(hours=1),
            receipts=(receipt(EnumReceiptState.FAILED_DIRTY),),
        )
    )
    assert d.decision is EnumRefreshDecision.ALERT_FAILED_DIRTY
    assert d.command is None
    assert d.alert is not None
    assert "FAILED_DIRTY" in d.alert


def test_non_transient_blocked_reason_does_not_retry() -> None:
    other = receipt(EnumReceiptState.BLOCKED, reason="SOMETHING_ELSE")
    assert (
        decide(HandlerLaneRefreshSchedule(), OPEN + timedelta(hours=1), other)
        is EnumRefreshDecision.NO_RETRY_REASON
    )


NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
FRESH = "f" * 40


def line(*receipts: ModelLaneReceipt, fresh: str = FRESH) -> tuple[str, ...]:
    return (
        HandlerLaneGroundStateLine()
        .handle(
            ModelLaneGroundStateRequest(
                lane_id=LANE, receipts=receipts, fresh_identity_hash=fresh, now=NOW
            )
        )
        .alarms
    )


def good(
    *,
    state: EnumReceiptState = EnumReceiptState.GATED_OK,
    ended_at: datetime = NOW - timedelta(hours=2),
    identity: str = FRESH,
) -> ModelLaneReceipt:
    return receipt(state, ended_at=ended_at, identity=identity)


def test_line_is_quiet_for_a_fresh_golden_receipt() -> None:
    assert line(good()) == ()


def test_line_alarms_when_the_receipt_is_older_than_26_hours() -> None:
    assert line(good(ended_at=NOW - timedelta(hours=26, minutes=1))) == ("stale",)
    assert line(good(ended_at=NOW - timedelta(hours=26))) == ()


def test_line_alarms_when_the_state_is_not_golden() -> None:
    assert line(good(state=EnumReceiptState.GATE_FAILED)) == ("state",)


def test_line_alarms_on_identity_drift() -> None:
    assert line(good(identity="0" * 40)) == ("identity_drift",)


def test_line_alarms_when_there_is_no_receipt() -> None:
    assert line() == ("no_receipt",)
