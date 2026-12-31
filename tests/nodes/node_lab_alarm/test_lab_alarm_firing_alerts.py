# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The firing-alerts condition of node_lab_alarm (OMN-23934): a firing Prometheus rule reaches the alerts channel.

The documents below are the shape ``GET /api/v1/rules?type=alert`` answers. Host names are made up.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm as runtime
from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm_conditions as conditions
from omnimarket.nodes.node_lab_alarm.handlers.handler_firing_alert_rules import (
    HandlerFiringAlertRules,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_firing_alerts import (
    CONDITION,
    HandlerFiringAlerts,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_firing_alerts import (
    EnumFiringAlertsOutcome,
    ModelAlertRulesReading,
    ModelAlertRulesRequest,
    ModelFiringAlertsCommand,
    ModelFiringAlertsResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelFiringAlertsSettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import AlertRulesUnreadableError
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_NOW = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
_LOAD = "LabHostLoadAboveCores"
_DISK = "LabHostDiskOver"


def _rule(
    name: str, *hosts: str, health: str = "ok", state: str = "firing"
) -> dict[str, Any]:
    """One alerting rule as the rules API reports it, with one series per host."""
    return {
        "name": name,
        "type": "alerting",
        "health": health,
        "state": state if hosts else "inactive",
        "alerts": [
            {
                "labels": {"alertname": name, "host": host},
                "annotations": {"summary": f"{host} load is above its core count"},
                "state": state,
                "activeAt": "2026-12-31T08:30:00.5Z",
            }
            for host in hosts
        ],
    }


def _document(*rules: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {"groups": [{"name": "lab-hosts", "rules": list(rules)}]},
    }


@contextmanager
def _prometheus(answer: bytes, *, status: int = 200) -> Iterator[tuple[str, list[str]]]:
    """A Prometheus stand-in on the loopback; yields its URL and the paths it was asked for."""
    asked: list[str] = []

    class _Answer(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Answer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", asked
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _ask(url: str) -> ModelAlertRulesReading:
    return HandlerFiringAlertRules().handle(
        ModelAlertRulesRequest(url=url, timeout_seconds=10)
    )


def _read(document: object) -> ModelAlertRulesReading:
    with _prometheus(json.dumps(document).encode()) as (url, _):
        return _ask(url)


class _Reader:
    """Serves the given rules document; None refuses to be read."""

    def __init__(self, document: dict[str, Any] | None) -> None:
        self.document = document

    def handle(self, request: ModelAlertRulesRequest) -> ModelAlertRulesReading:
        if self.document is None:
            raise AlertRulesUnreadableError("rules fixture is unreadable")
        return _read(self.document)


class _Rig:
    def __init__(
        self, document: dict[str, Any] | None, *names: str, state: Any = None
    ) -> None:
        self.reader = _Reader(document)
        self.channel = InMemoryAlarmChannel()
        self.delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (
                        _SRC / "node_lab_alarm_deliver_effect/overlay.example.yaml"
                    ).read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=InMemoryAlarmLedger(),
            state=state or InMemoryDeliveryState(),
            clock=lambda: _NOW,
        )
        self.handler = HandlerFiringAlerts(
            settings=ModelFiringAlertsSettings(
                prometheus_url="http://prometheus.invalid",
                alert_names=names or (_LOAD,),
                timeout_seconds=10,
            ),
            reader=self.reader,
            delivery=self.delivery,
        )

    def run(self, *, write: bool = True) -> ModelFiringAlertsResult:
        return self.handler.handle(
            ModelFiringAlertsCommand(correlation_id="run-1", write=write)
        )


def test_a_firing_named_rule_is_posted_once_for_each_series() -> None:
    rig = _Rig(_document(_rule(_LOAD, "h-one", "h-two")))

    result = rig.run()

    assert result.outcome is EnumFiringAlertsOutcome.ALARM
    assert [line.partition(": ")[0] for line in result.alarms] == [
        f"{_LOAD}/host=h-one",
        f"{_LOAD}/host=h-two",
    ]
    assert "h-one load is above its core count" in result.alarms[0]
    assert "2026-12-31T08:30:00.5Z" in result.alarms[0]
    assert len(rig.channel.posts) == 2
    rig.run()
    assert len(rig.channel.posts) == 2


def test_a_rule_that_is_not_named_and_a_pending_series_reach_nobody() -> None:
    rig = _Rig(_document(_rule(_LOAD, "h-one", state="pending"), _rule(_DISK, "h-one")))

    result = rig.run()

    assert result.outcome is EnumFiringAlertsOutcome.OK
    assert result.alarms == ()
    assert rig.channel.posts == []


def test_a_series_that_stops_firing_and_fires_again_is_posted_again() -> None:
    rig = _Rig(_document(_rule(_LOAD, "h-one", "h-two")))
    first = rig.run()
    rig.reader.document = _document(_rule(_LOAD, "h-two"))
    second = rig.run()
    posted = len(rig.channel.posts)

    rig.reader.document = _document(_rule(_LOAD, "h-one", "h-two"))
    third = rig.run()

    assert [(run.reasons, len(run.alarms)) for run in (first, second, third)] == [
        ((), 2),
        ((), 1),
        ((), 2),
    ]
    assert second.delivery
    assert third.delivery
    assert len(rig.channel.posts) == posted + 1, (second.delivery, third.delivery)


@pytest.mark.parametrize(
    ("document", "reason"),
    [
        (None, "unreadable:rules"),
        (_document(_rule(_DISK)), f"no-rule:{_LOAD}"),
        (_document(_rule(_LOAD, health="err")), f"rule-not-evaluated:{_LOAD}"),
        (_document(_rule(_LOAD, health="unknown")), f"rule-not-evaluated:{_LOAD}"),
    ],
)
def test_a_named_rule_that_cannot_be_judged_is_indeterminate(
    document: dict[str, Any] | None, reason: str
) -> None:
    rig = _Rig(document)

    result = rig.run()

    assert result.outcome is EnumFiringAlertsOutcome.INDETERMINATE
    assert result.reasons == (reason,)
    assert result.failure == f"indeterminate:{reason}"


def test_an_unjudged_rule_keeps_its_open_alarm_and_does_not_hide_another() -> None:
    state = InMemoryDeliveryState()
    rig = _Rig(_document(_rule(_LOAD, "h-one")), _LOAD, _DISK, state=state)
    rig.reader.document = _document(_rule(_LOAD, "h-one"), _rule(_DISK))
    rig.run()
    rig.reader.document = _document(_rule(_DISK, "h-one"))

    missing = rig.run()
    rig.reader.document = _document(_rule(_LOAD, "h-one"), _rule(_DISK, "h-one"))
    rig.run()

    assert missing.outcome is EnumFiringAlertsOutcome.ALARM
    assert missing.reasons == (f"no-rule:{_LOAD}",)
    # One post for the load series and one for the disk series: the missing rule cleared nothing.
    assert len(rig.channel.posts) == 2


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (b"not json", 200),
        (b'{"status": "error"}', 200),
        (b'{"status": "success", "data": {}}', 200),
        (b"{}", 503),
    ],
)
def test_the_real_reader_refuses_an_answer_that_is_not_a_rule_list(
    answer: bytes, status: int
) -> None:
    with (
        _prometheus(answer, status=status) as (url, asked),
        pytest.raises(AlertRulesUnreadableError),
    ):
        _ask(url)
    assert asked == ["/api/v1/rules?type=alert"]


def test_the_real_reader_refuses_a_url_nothing_answers() -> None:
    with _prometheus(b"{}") as (url, _):
        pass
    with pytest.raises(AlertRulesUnreadableError):
        _ask(url)


def test_a_probe_reads_and_posts_nothing() -> None:
    rig = _Rig(_document(_rule(_LOAD, "h-one")))

    assert rig.run(write=False).outcome is EnumFiringAlertsOutcome.ALARM
    assert rig.channel.posts == []


def test_the_contract_routes_and_schedules_the_condition() -> None:
    contract = yaml.safe_load(
        (_SRC / "node_lab_alarm/contract.yaml").read_text(encoding="utf-8")
    )
    topics = load_topics()
    for role in ("started", "completed", "failed"):
        assert (
            topics[f"firing_alerts_run_{role}"]
            in contract["externally_consumed_topics"]
        )
    assert "firing_alerts_requested" in contract["topics"]
    rows = [r for r in contract["alarm_sources"] if r["condition"] == CONDITION]
    assert [(r["severity"], r["posts_via"]) for r in rows] == [("page", "router")]
    assert "firing-alerts" in SCHEDULABLE_VERBS
    result = _Rig(_document(_rule(_LOAD))).run()
    assert [t for t, _ in events_for(result, topics)] == [
        topics["firing_alerts_run_started"],
        topics["firing_alerts_run_completed"],
    ]


def test_the_verbs_on_the_runtime_backend_read_prometheus_and_only_the_run_posts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """From the command line: the overlay picks the reader; only Prometheus and the channel stand in."""
    raw = yaml.safe_load(
        (_SRC / "node_lab_alarm/overlay.example.yaml").read_text(encoding="utf-8")
    )
    raw["bus"]["backend"] = "runtime"
    rig = _Rig(None)
    monkeypatch.setattr(conditions, "_delivery_for", lambda _: rig.delivery)

    with _prometheus(json.dumps(_document(_rule(_LOAD, "h-one"))).encode()) as (
        url,
        _,
    ):
        raw["firing_alerts"]["prometheus_url"] = url
        overlay = ModelLabAlarmOverlay.model_validate(raw)
        monkeypatch.setattr(runtime, "load_overlay", lambda: overlay)

        assert runtime.main(["firing-alerts-probe"]) == 2
        assert rig.channel.posts == []
        assert runtime.main(["firing-alerts"]) == 2

    assert len(rig.channel.posts) == 1
