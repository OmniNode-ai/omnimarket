# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An alarm row that needs an act is also a MSG to the lane that owns it, in the same append, once per episode."""

from __future__ import annotations

import json
import shlex
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_health_alarm import (
    HandlerTemporalHealthAlarm,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_unconfigured_worker import (
    HandlerTemporalUnconfiguredWorker,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_health_alarm import (
    ModelScheduleRuns,
    ModelTemporalHealthAlarmRequest,
    ModelTemporalHealthFacts,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_unconfigured_worker import (
    ModelTemporalUnconfiguredWorkerRequest,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.runtime_temporal_health_alarm import (
    ledger_appender,
    load_settings,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 27, 0, 10, 0, tzinfo=UTC)

# A stand-in bus append command: it keeps each call's rows and answers with the status the test names.
FAKE_COMMAND = """\
import json, pathlib, sys
args = sys.argv[1:]
log = pathlib.Path(args[args.index("--out") + 1])
status_file = pathlib.Path(args[args.index("--status-file") + 1])
status = status_file.read_text() if status_file.exists() else "accepted"
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": args, "rows": sys.stdin.read().splitlines()}) + "\\n")
print(json.dumps({"status": status, "message": "fake"}))
sys.exit(65 if status == "refused" else 0)
"""


class Bus:
    def __init__(self, tmp_path: Path) -> None:
        script = tmp_path / "fake_append.py"
        script.write_text(FAKE_COMMAND, encoding="utf-8")
        self.log = tmp_path / "calls.jsonl"
        self.status_file = tmp_path / "status"
        command = [sys.executable, str(script), "--out", str(self.log)]
        command += ["--status-file", str(self.status_file)]
        self.environ = {
            "ONEX_LEDGER_BUS_APPEND_COMMAND": shlex.join(command),
            "ONEX_LEDGER_HOST_NAME": "h-test",
        }

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(x)["rows"] for x in self.log.read_text().splitlines()]

    def messages(self) -> list[grammar.Row]:
        parsed = [grammar.parse_row(row) for call in self.calls() for row in call]
        return [row for row in parsed if row is not None and row.row_type == "MSG"]


def _handler(bus: Bus) -> HandlerTemporalHealthAlarm:
    settings = load_settings({})
    return HandlerTemporalHealthAlarm(
        settings=settings,
        append=ledger_appender(
            bus.environ,
            settings.row_lane,
            orchestrator_lane=settings.orchestrator_lane,
        ),
    )


def _request(
    tmp_path: Path,
    minute: int,
    *,
    healthy: bool,
    schedules: tuple[ModelScheduleRuns, ...] = (),
) -> ModelTemporalHealthAlarmRequest:
    at = NOW + timedelta(minutes=minute)
    facts = ModelTemporalHealthFacts(
        read_at=at,
        server_answers=True,
        worker_polling=healthy,
        newest_poll_at=at if healthy else None,
        schedule_runs=schedules,
    )
    return ModelTemporalHealthAlarmRequest(
        facts=facts, host="h-test", state_dir=tmp_path / "state"
    )


def test_an_alarm_episode_sends_one_msg_to_the_orchestrator_lane(
    tmp_path: Path,
) -> None:
    bus = Bus(tmp_path)
    handler = _handler(bus)
    for minute in range(4):
        handler.handle(_request(tmp_path, minute, healthy=False))
    (msg,) = bus.messages()
    lane = load_settings({}).orchestrator_lane
    assert lane.startswith("orchestrator-")
    assert msg.token("to") == lane
    assert msg.token("from") == "temporal-health-alarm"
    assert "worker-not-polling" in msg.text
    assert grammar.row_refusals(msg.text) == []
    # the STATUS row and its MSG travel in one append, so neither lands without the other
    (call,) = bus.calls()
    assert [grammar.parse_row(row).row_type for row in call] == ["STATUS", "MSG"]


def test_the_recovery_row_sends_no_msg_and_a_new_episode_sends_its_own(
    tmp_path: Path,
) -> None:
    bus = Bus(tmp_path)
    handler = _handler(bus)
    handler.handle(_request(tmp_path, 0, healthy=False))
    handler.handle(_request(tmp_path, 1, healthy=True))
    assert len(bus.messages()) == 1
    assert len(bus.calls()) == 2
    assert len(bus.calls()[1]) == 1
    handler.handle(_request(tmp_path, 2, healthy=False))
    first, second = bus.messages()
    assert first.token("id") != second.token("id")


def test_a_refused_append_is_sent_again_and_lands_once(tmp_path: Path) -> None:
    bus = Bus(tmp_path)
    handler = _handler(bus)
    bus.status_file.write_text("refused")
    assert handler.handle(_request(tmp_path, 0, healthy=False)).outcome == "unappended"
    bus.status_file.write_text("accepted")
    assert handler.handle(_request(tmp_path, 1, healthy=False)).outcome == "appended"
    handler.handle(_request(tmp_path, 2, healthy=False))
    assert [len(call) for call in bus.calls()] == [2, 2]


def test_schedule_and_server_alarms_of_one_tick_have_their_own_msg_ids(
    tmp_path: Path,
) -> None:
    bus = Bus(tmp_path)
    runs = ModelScheduleRuns(schedule_id="onex-floor-fill", statuses=("failed",) * 2)
    _handler(bus).handle(_request(tmp_path, 0, healthy=False, schedules=(runs,)))
    messages = bus.messages()
    assert len({m.token("id") for m in messages}) == 2
    assert any("onex-floor-fill" in m.text for m in messages)
    # the ledger declares an id once: each append must be accepted after the ones before it
    written = ""
    ledger = min(grammar.GOVERNED_LEDGER_NAMES)
    for call in bus.calls():
        payload = "\n".join(call)
        assert [grammar.row_refusals(row) for row in call] == [[], []]
        assert grammar.refusal_for_state(payload, written, ledger) is None
        written += payload + "\n"


def test_an_unconfigured_worker_alarm_sends_a_msg(tmp_path: Path) -> None:
    bus = Bus(tmp_path)
    handler = HandlerTemporalUnconfiguredWorker(
        append=ledger_appender(bus.environ, orchestrator_lane="orchestrator-test")
    )
    for minute in (0, 90, 91):
        handler.handle(
            ModelTemporalUnconfiguredWorkerRequest(
                module="m.worker",
                serving=False,
                read_at=NOW + timedelta(minutes=minute),
                host="h-test",
                state_dir=tmp_path / "state",
            )
        )
    (msg,) = bus.messages()
    assert msg.token("to") == "orchestrator-test"
    assert "m.worker" in msg.text


def test_an_owner_that_is_a_lane_gets_the_msg_itself(tmp_path: Path) -> None:
    bus = Bus(tmp_path)
    row = (
        "2026-12-27T00:10:00Z | STATUS | lane=temporal-health-alarm | src=alarm | alarm=temporal-down"
        " | host=h-test | state=alarm | owner=devhealth-1 | owner_line=read the log | down"
    )
    append = ledger_appender(bus.environ, orchestrator_lane="orchestrator-test")
    assert append(row) == ""
    (msg,) = bus.messages()
    assert msg.token("to") == "devhealth-1"
