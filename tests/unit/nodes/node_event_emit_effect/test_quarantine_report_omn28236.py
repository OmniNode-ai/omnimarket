# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Records the spool sets aside are reported to the lab alarm's delivery (OMN-28236)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiokafka.errors import TopicAuthorizationFailedError

from omnimarket.models.lab_alarm_delivery import ModelLabAlarmDeliveryRequest
from omnimarket.nodes.contract_topics import lab_alarm_delivery_requested_topic
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.spool.quarantine_report import (
    report_quarantine,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import (
    SpoolOutbox,
    SpoolRecord,
)
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    EnumDurabilityTier,
)

pytestmark = pytest.mark.unit

ALARM_TOPIC = "onex.cmd.omnimarket.lab-alarm-delivery-requested.v1"
NOW = datetime(2026, 12, 24, 3, 0, tzinfo=UTC)
RETRY_AFTER = timedelta(seconds=30)


class _Publisher:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[ModelLabAlarmDeliveryRequest] = []
        self.attempts = 0

    def __call__(self, topic: str, payload: Any, **_: object) -> None:
        self.attempts += 1
        if self.fail:
            raise RuntimeError("refused")
        assert topic == ALARM_TOPIC
        self.sent.append(
            ModelLabAlarmDeliveryRequest.model_validate(payload["payload"])
        )


def _set_aside(
    spool: Path, name: str, day: str, topic: str = "onex.evt.x.a.v1"
) -> Path:
    quarantine = spool / "quarantine"
    quarantine.mkdir(parents=True, exist_ok=True)
    path = quarantine / f"{name}.reason.json"
    path.write_text(
        json.dumps(
            {
                "quarantined_at": f"{day}T01:02:03Z",
                "reason_code": "topic_authorization_denied",
                "topic": topic,
                "detail": "a detail that is never repeated",
            }
        ),
        encoding="utf-8",
    )
    return path


def _report(spool: Path, publisher: _Publisher, now: datetime = NOW) -> None:
    report_quarantine(
        spool / "quarantine",
        spool / "alarms" / "quarantine.alarm.json",
        host="host-a",
        topic=ALARM_TOPIC,
        publish=publisher,
        now=now,
        retry_after=RETRY_AFTER,
    )


def test_one_request_for_a_set_of_subjects_however_often_it_drains(
    tmp_path: Path,
) -> None:
    publisher = _Publisher()
    _set_aside(tmp_path, "a", "2026-12-21")
    _set_aside(tmp_path, "b", "2026-12-21")

    _report(tmp_path, publisher)
    _set_aside(tmp_path, "c", "2026-12-21")
    _report(tmp_path, publisher)

    (request,) = publisher.sent
    assert request.outcome == "ALARM"
    (alarm,) = request.alarms
    assert alarm.subject == (
        "host-a onex.evt.x.a.v1 topic_authorization_denied 2026-12-21"
    )
    assert alarm.detail.startswith("2 event(s) set aside")
    assert "never repeated" not in request.model_dump_json()


def test_a_later_day_is_a_new_subject_and_ends_the_earlier_one(tmp_path: Path) -> None:
    publisher = _Publisher()
    _set_aside(tmp_path, "a", "2026-12-21")
    _report(tmp_path, publisher)

    _set_aside(tmp_path, "b", "2026-12-23")
    _report(tmp_path, publisher)

    assert len(publisher.sent) == 2
    assert publisher.sent[1].alarms[0].subject.endswith("2026-12-23")
    assert publisher.sent[1].cleared_subjects == (publisher.sent[0].alarms[0].subject,)


def test_an_emptied_quarantine_sends_one_ok(tmp_path: Path) -> None:
    publisher = _Publisher()
    path = _set_aside(tmp_path, "a", "2026-12-21")
    _report(tmp_path, publisher)

    path.unlink()
    _report(tmp_path, publisher)
    _report(tmp_path, publisher)

    assert [r.outcome for r in publisher.sent] == ["ALARM", "OK"]


def test_nothing_set_aside_publishes_nothing(tmp_path: Path) -> None:
    publisher = _Publisher()
    _report(tmp_path, publisher)
    assert publisher.attempts == 0


def test_a_refused_request_is_retried_later_and_not_on_every_drain(
    tmp_path: Path,
) -> None:
    publisher = _Publisher(fail=True)
    _set_aside(tmp_path, "a", "2026-12-21")

    _report(tmp_path, publisher)
    _report(tmp_path, publisher, NOW + timedelta(seconds=2))
    assert publisher.attempts == 1

    publisher.fail = False
    _report(tmp_path, publisher, NOW + RETRY_AFTER)
    assert len(publisher.sent) == 1


def test_the_emit_that_quarantines_a_record_asks_for_the_alarm(tmp_path: Path) -> None:
    ungranted = "onex.evt.omniclaude.omn28236-ungranted.v1"
    spool = SpoolOutbox(tmp_path / "spool")
    spool.append(
        SpoolRecord(
            event_id="poison-1",
            event_type="team.evidence.written",
            topic=ungranted,
            tier=EnumDurabilityTier.TELEMETRY,
            payload={"session_id": "s"},
            partition_key="s",
            correlation_id=None,
            queued_at=NOW,
        )
    )
    asked: list[ModelLabAlarmDeliveryRequest] = []

    class _Adapter:
        def publish(self, topic: str, payload: Any, **_: object) -> None:
            if topic == ungranted:
                cause = TopicAuthorizationFailedError(topic)
                raise RuntimeError(f"refused: {topic}") from cause
            if topic == ALARM_TOPIC:
                asked.append(
                    ModelLabAlarmDeliveryRequest.model_validate(payload["payload"])
                )

    handler = HandlerEventEmitEffect(spool=spool, publish_adapter=_Adapter())
    handler.handle(
        ModelEmitRequest(
            event_type="session.started", payload={"session_id": "current"}
        )
    )

    (request,) = asked
    assert ungranted in request.alarms[0].subject


def test_the_request_topic_is_the_one_the_delivery_subscribes() -> None:
    assert lab_alarm_delivery_requested_topic() == ALARM_TOPIC
