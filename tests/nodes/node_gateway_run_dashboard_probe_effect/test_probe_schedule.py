# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The probe on the runtime tick: when it may spend a paid request, and what it says when it does not pass.

Failure modes: a second request inside a day; a request after a runtime restart, after a run that died, after an alarm
that could not be sent, from a second runtime on the same tick, or with nowhere to keep the run; a request with no customer
key; a schedule shorter than a day that stops the tick or is accepted; a damaged record that stops the check in silence; a
run that is not a PASS with no alarm; a check that could not run reading as quiet; an alarm row on every runtime that was
never given the overlay; an alarm asked for on a topic the delivery node does not read; a broken overlay taken for a missing one.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.handlers.handler_gateway_run_dashboard_probe_scheduled import (
    NODE_NAME,
    HandlerGatewayRunDashboardProbeScheduled,
)
from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.models.model_gateway_run_dashboard_probe import (
    ModelProbeClause,
    ModelProbeReading,
)

pytestmark = pytest.mark.unit
#: Written out, not imported: the handler's own constant would hide a wrong topic.
ALARM_TOPIC = "onex.cmd.omnimarket.lab-alarm-delivery-requested.v1"
NODES = Path(__file__).parents[3] / "src/omnimarket/nodes"
T0 = datetime(2026, 12, 28, 6, 0, tzinfo=UTC)
GOOD = ModelProbeClause(name="model equals the receipt", ok=True, detail="same")
BAD = ModelProbeClause(name="cost equals the receipt", ok=False, detail="$9.99")


class Died(BaseException):
    """The process went away in the middle of the run."""


class CountingProber:
    """Stands in for the paid run and counts how often it was asked for."""

    gateway = "https://gateway.example.com"

    def __init__(
        self, answer: ModelProbeReading | BaseException, takes_s: float = 0
    ) -> None:
        self.answer = answer
        self.takes_s = takes_s
        self.sent = 0

    def run_probe(self) -> ModelProbeReading:
        self.sent += 1
        time.sleep(self.takes_s)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


class Wall:
    """The clock the handlers under test read."""

    now = T0


def tick(at: datetime, read_at: datetime | None = None) -> ModelRuntimeTick:
    """The tick of ``at``; the wall clock says the same unless it is read late."""
    Wall.now = read_at or at
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="fixture",
        tick_interval_ms=1000,
    )


def overlay(tmp_path: Path, **changed: Any) -> dict[str, Any]:
    return {
        "job_id": "gateway_run_dashboard_probe",
        "run_interval_seconds": 86400,
        "grace_seconds": 3600,
        "state_dir": str(tmp_path / "state"),
        "history_keep": 3,
        "probe": {
            "base_url": "https://gateway.example.com",
            "api_key_file": str(tmp_path / "no-such.key"),
            "onex_bin_dir": "/usr/bin",
            "chrome_binary": "/usr/bin/true",
            "other_tenant_workflow_id": str(uuid4()),
            "onex_timeout_seconds": 300,
            "page_timeout_seconds": 20,
            "page_poll_seconds": 0.1,
        },
    } | changed


def environ(tmp_path: Path, **changed: Any) -> dict[str, str]:
    held = tmp_path / "settings" / NODE_NAME
    held.mkdir(parents=True, exist_ok=True)
    (held / "overlay.yaml").write_text(yaml.safe_dump(overlay(tmp_path, **changed)))
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "settings")}


def build(
    tmp_path: Path, prober: CountingProber
) -> tuple[HandlerGatewayRunDashboardProbeScheduled, list[tuple[str, bytes]]]:
    sent: list[tuple[str, bytes]] = []
    return (
        HandlerGatewayRunDashboardProbeScheduled(
            event_publisher=lambda topic, value: sent.append((topic, value)),
            prober_factory=lambda _: prober,
            environ=environ(tmp_path),
            clock=lambda: Wall.now,
        ),
        sent,
    )


async def test_one_request_a_day_even_across_a_restart(tmp_path: Path) -> None:
    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)))
    first, _ = build(tmp_path, prober)
    event = await first.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert await first.handle(tick(T0 + timedelta(hours=23))) is None
    restarted, _ = build(tmp_path, prober)
    assert await restarted.handle(tick(T0 + timedelta(hours=23, minutes=59))) is None
    assert prober.sent == 1
    assert await restarted.handle(tick(T0 + timedelta(days=1))) is not None
    assert prober.sent == 2


async def test_a_schedule_shorter_than_a_day_is_refused_without_stopping_the_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "onex-state"))
    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)))
    handler = HandlerGatewayRunDashboardProbeScheduled(
        prober_factory=lambda _: prober,
        environ=environ(tmp_path, run_interval_seconds=86399),
    )
    assert await handler.handle(tick(T0)) is None
    assert prober.sent == 0
    queued = "".join(
        f.read_text() for f in (tmp_path / "onex-state").rglob("*") if f.is_file()
    )
    assert "run_interval_seconds" in queued


async def test_a_run_that_died_is_not_paid_for_again(tmp_path: Path) -> None:
    prober = CountingProber(Died())
    first, _ = build(tmp_path, prober)
    with pytest.raises(Died):
        await first.handle(tick(T0))
    restarted, _ = build(tmp_path, prober)
    assert await restarted.handle(tick(T0 + timedelta(minutes=5))) is None
    assert prober.sent == 1


async def test_a_refused_alarm_neither_loses_the_run_nor_pays_again(
    tmp_path: Path,
) -> None:
    def refuse(topic: str, value: bytes) -> None:
        raise ConnectionError("the bus is gone")

    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)))
    handler = HandlerGatewayRunDashboardProbeScheduled(
        event_publisher=refuse,
        prober_factory=lambda _: prober,
        environ=environ(tmp_path),
        clock=lambda: Wall.now,
    )
    event = await handler.handle(tick(T0))
    assert event is not None
    assert "the bus is gone" in event.detail
    kept = json.loads((tmp_path / "state" / "runs.jsonl").read_text())
    assert kept["alarm_requested"] is False
    restarted, _ = build(tmp_path, prober)
    assert await restarted.handle(tick(T0 + timedelta(hours=1))) is None
    assert prober.sent == 1


async def test_with_nowhere_to_keep_the_run_nothing_is_sent(tmp_path: Path) -> None:
    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)))
    (tmp_path / "state").write_text("a file where the folder should be")
    for minute in range(3):
        handler, sent = build(tmp_path, prober)
        event = await handler.handle(tick(T0 + timedelta(minutes=minute)))
        assert event is not None
        assert event.outcome == "failed"
        asked = ModelLabAlarmDeliveryRequest.model_validate_json(sent[0][1])
        assert {a.subject for a in asked.alarms} == {"the check could not run"}
    assert prober.sent == 0


async def test_two_runtimes_on_the_same_tick_send_one_request(tmp_path: Path) -> None:
    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)), takes_s=0.3)
    one, _ = build(tmp_path, prober)
    two, _ = build(tmp_path, prober)
    same = tick(T0)
    events = await asyncio.gather(one.handle(same), two.handle(same))
    assert prober.sent == 1
    assert events.count(None) == 1


async def test_a_restart_does_not_move_the_next_run(tmp_path: Path) -> None:
    """The restarted runtime counts from the last run, not from its own start."""
    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)))
    first, _ = build(tmp_path, prober)
    await first.handle(tick(T0))
    restarted, _ = build(tmp_path, prober)
    assert await restarted.handle(tick(T0 + timedelta(hours=20))) is None
    assert await restarted.handle(tick(T0 + timedelta(hours=24))) is not None


async def test_a_backlog_of_old_ticks_sends_one_request(tmp_path: Path) -> None:
    """A bus that replays the ticks of the days a runtime was down hands them over within one minute."""
    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)))
    handler, _ = build(tmp_path, prober)
    back = T0 + timedelta(days=3)
    for day in range(3):
        await handler.handle(tick(T0 + timedelta(days=day), read_at=back))
    restarted, _ = build(tmp_path, prober)
    await restarted.handle(tick(T0 + timedelta(days=2), read_at=back))
    assert prober.sent == 1


@pytest.mark.parametrize(
    "damaged",
    [b"", b"2026-12-28T0", b"\xff\xfe", b"2026-12-28", b"2027-12-28T06:00:00+00:00"],
)
async def test_a_damaged_record_alarms_once_and_the_check_goes_on(
    tmp_path: Path, damaged: bytes
) -> None:
    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)))
    first, _ = build(tmp_path, prober)
    await first.handle(tick(T0))
    (tmp_path / "state" / "last-scheduled-run").write_bytes(damaged)
    (tmp_path / "state" / "runs.jsonl").write_bytes(b'{"trigger": "sch\n')
    restarted, sent = build(tmp_path, prober)
    event = await restarted.handle(tick(T0 + timedelta(hours=1)))
    assert event is not None
    assert "last-scheduled-run" in event.detail
    assert await restarted.handle(tick(T0 + timedelta(hours=2))) is None
    assert len(sent) == 1
    assert prober.sent == 1
    assert await restarted.handle(tick(T0 + timedelta(hours=25))) is not None
    assert prober.sent == 2


async def test_with_no_key_it_says_so_and_asks_for_the_alarm(tmp_path: Path) -> None:
    sent: list[tuple[str, bytes]] = []
    handler = HandlerGatewayRunDashboardProbeScheduled(
        event_publisher=lambda topic, value: sent.append((topic, value)),
        environ=environ(tmp_path),
    )
    event = await handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "PRECONDITION-ABSENT" in event.detail
    assert "the customer key is in place" in event.detail
    assert "run=None" in event.detail
    asked = ModelLabAlarmDeliveryRequest.model_validate_json(sent[0][1])
    assert "the customer key is in place" in {a.subject for a in asked.alarms}


@pytest.mark.parametrize(
    ("answer", "outcome", "subjects"),
    [
        (ModelProbeReading(clauses=(GOOD,)), EnumDeliveryCondition.OK, set()),
        (
            ModelProbeReading(clauses=(GOOD, BAD)),
            EnumDeliveryCondition.ALARM,
            {BAD.name},
        ),
        (
            RuntimeError("Chrome did not start"),
            EnumDeliveryCondition.ALARM,
            {"the check could not run"},
        ),
        (
            ModelProbeReading(),
            EnumDeliveryCondition.ALARM,
            {"the check could not run"},
        ),
    ],
)
async def test_every_run_asks_for_an_alarm_or_clears_it(
    tmp_path: Path,
    answer: ModelProbeReading | Exception,
    outcome: EnumDeliveryCondition,
    subjects: set[str],
) -> None:
    handler, sent = build(tmp_path, CountingProber(answer))
    event = await handler.handle(tick(T0))
    assert [topic for topic, _ in sent] == [ALARM_TOPIC]
    asked = ModelLabAlarmDeliveryRequest.model_validate_json(sent[0][1])
    assert asked.outcome is outcome
    assert {a.subject for a in asked.alarms} == subjects
    assert event is not None
    assert (event.outcome == "completed") is (outcome is EnumDeliveryCondition.OK)


async def test_a_failed_run_asks_for_the_alarm_on_the_topic_the_delivery_node_reads(
    tmp_path: Path,
) -> None:
    handler, sent = build(
        tmp_path, CountingProber(ModelProbeReading(clauses=(GOOD, BAD)))
    )
    await handler.handle(tick(T0))
    ((topic, payload),) = sent
    assert topic == ALARM_TOPIC
    asked = ModelLabAlarmDeliveryRequest.model_validate_json(payload)
    assert asked.outcome is EnumDeliveryCondition.ALARM
    (alarm,) = asked.alarms
    assert alarm.subject == BAD.name
    assert BAD.detail in alarm.detail
    delivery = yaml.safe_load(
        (NODES / "node_lab_alarm_deliver_effect/contract.yaml").read_text()
    )
    assert ALARM_TOPIC in delivery["event_bus"]["subscribe_topics"]


def refusal_rows(state: Path) -> list[str]:
    """Every file the refusal latch wrote, as text: an open alarm row is one of them."""
    return [f.read_text() for f in state.rglob("*") if f.is_file()]


async def test_a_runtime_without_the_overlay_leaves_the_node_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "queue"))
    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)))
    sent: list[tuple[str, bytes]] = []
    handler = HandlerGatewayRunDashboardProbeScheduled(
        event_publisher=lambda topic, value: sent.append((topic, value)),
        prober_factory=lambda _: prober,
        environ={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "none")},
    )
    for hours in (0, 1, 30):
        assert await handler.handle(tick(T0 + timedelta(hours=hours))) is None
    assert prober.sent == 0
    assert sent == []
    assert refusal_rows(tmp_path) == []
    assert [r.message for r in caplog.records if r.levelname == "ERROR"] == []


async def test_a_broken_overlay_is_refused_with_an_alarm_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "queue"))
    prober = CountingProber(ModelProbeReading(clauses=(GOOD,)))
    handler = HandlerGatewayRunDashboardProbeScheduled(
        prober_factory=lambda _: prober,
        environ=environ(tmp_path, history_keep="many"),
    )
    assert await handler.handle(tick(T0)) is None
    assert prober.sent == 0
    rows = refusal_rows(tmp_path / "queue")
    assert any(NODE_NAME in row and "cause=settings-refused" in row for row in rows)
