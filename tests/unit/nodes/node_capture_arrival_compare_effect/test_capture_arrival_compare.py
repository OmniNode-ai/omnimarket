"""Sent against arrived, per host and source (OMN-28246).

The recorded reading: in one hour the lab workers' transcripts held 1,419 tool
calls and the events table held 247 of them.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from omnibase_spi.protocols.services import ProtocolSecretStore

from omnimarket.inference.secret_store_resolver import injected_secret_store
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.handlers.count_transcript_hour import (
    count_transcript_hour,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.handlers.handler_capture_arrival_compare import (
    HandlerCaptureArrivalCompare,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.handlers.postgres_arrived_reader import (
    open_arrived_reader,
    reads_source_ref,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.models import (
    EnumArrivalStatus,
    ModelArrivedCount,
    ModelCaptureArrivalCompareRequest,
    ModelCaptureArrivalSettings,
    ModelHostTranscriptCount,
    ModelSourceCount,
)

pytestmark = pytest.mark.unit

END = datetime(2026, 12, 23, 23, 40, tzinfo=UTC)
START = END - timedelta(hours=1)


class FakeReader:
    def __init__(self, rows: Sequence[ModelArrivedCount] = (), error: bool = False):
        self.rows = tuple(rows)
        self.error = error
        self.windows: list[tuple[datetime, datetime]] = []

    def read(self, start: datetime, end: datetime) -> Sequence[ModelArrivedCount]:
        self.windows.append((start, end))
        if self.error:
            raise RuntimeError("no database")
        return self.rows


class FakePublisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, ModelLabAlarmDeliveryRequest]] = []

    def __call__(self, topic: str, payload: bytes) -> None:
        self.sent.append(
            (topic, ModelLabAlarmDeliveryRequest.model_validate_json(payload))
        )


def _published(
    host: str = "lab-workers",
    tool_calls: int = 1419,
    start: datetime = START,
) -> ModelHostTranscriptCount:
    return ModelHostTranscriptCount(
        host=host,
        window_start=start,
        window_end=start + timedelta(hours=1),
        sources=(ModelSourceCount(source="claude", tool_calls=tool_calls, prompts=3),),
    )


def _arrived(
    host: str = "lab-workers", tool_calls: int = 247
) -> tuple[ModelArrivedCount, ...]:
    return (
        ModelArrivedCount(host=host, source="claude", tool_calls=tool_calls, prompts=3),
    )


def _run(
    *,
    published: tuple[ModelHostTranscriptCount, ...],
    arrived: tuple[ModelArrivedCount, ...],
    settings: ModelCaptureArrivalSettings,
    reader: FakeReader | None = None,
):
    publisher = FakePublisher()
    rows = reader or FakeReader(arrived)
    handler = HandlerCaptureArrivalCompare(
        event_publisher=publisher,
        reader_factory=lambda: rows,
        settings_loader=lambda: settings,
    )
    result = handler.handle(
        ModelCaptureArrivalCompareRequest(
            correlation_id=uuid4(), window_end=END, published=published
        )
    )
    return result, publisher


SETTINGS = ModelCaptureArrivalSettings(allowed_gap=10, expected_hosts=("lab-workers",))


def test_recorded_reading_reports_the_gap() -> None:
    result, alarm = _run(
        published=(_published(),), arrived=_arrived(), settings=SETTINGS
    )
    (row,) = result.rows
    assert (row.host, row.source) == ("lab-workers", "claude")
    assert (row.sent_tool_calls, row.arrived_tool_calls, row.gap_tool_calls) == (
        1419,
        247,
        1172,
    )
    assert (row.sent_prompts, row.arrived_prompts, row.gap_prompts) == (3, 3, 0)
    assert result.status is EnumArrivalStatus.GAP
    ((topic, request),) = alarm.sent
    assert topic == "onex.cmd.omnimarket.lab-alarm-delivery-requested.v1"
    assert result.alarms == ("lab-workers/claude",)
    assert request.outcome is EnumDeliveryCondition.ALARM
    assert [a.subject for a in request.alarms] == ["lab-workers/claude"]


def test_gap_at_the_limit_is_ok() -> None:
    result, alarm = _run(
        published=(_published(tool_calls=257),), arrived=_arrived(), settings=SETTINGS
    )
    assert result.status is EnumArrivalStatus.OK
    assert alarm.sent[0][1].outcome is EnumDeliveryCondition.OK


def test_unset_limit_fails_the_run_naming_it() -> None:
    result, _ = _run(
        published=(_published(),),
        arrived=_arrived(),
        settings=ModelCaptureArrivalSettings(expected_hosts=("lab-workers",)),
    )
    assert result.status is EnumArrivalStatus.FAILED
    assert any("allowed_gap" in f for f in result.failures)


def test_unset_expected_hosts_fails_the_run_naming_it() -> None:
    result, _ = _run(
        published=(_published(),),
        arrived=_arrived(),
        settings=ModelCaptureArrivalSettings(allowed_gap=10),
    )
    assert result.status is EnumArrivalStatus.FAILED
    assert any("expected_hosts" in f for f in result.failures)


def test_store_with_no_record_fails_the_run_naming_both_settings() -> None:
    def no_record() -> ModelCaptureArrivalSettings:
        raise LookupError("no record")

    handler = HandlerCaptureArrivalCompare(
        reader_factory=lambda: FakeReader(_arrived()), settings_loader=no_record
    )
    result = handler.handle(
        ModelCaptureArrivalCompareRequest(
            correlation_id=uuid4(), window_end=END, published=(_published(),)
        )
    )
    assert result.status is EnumArrivalStatus.FAILED
    assert any("allowed_gap" in f for f in result.failures)
    assert any("expected_hosts" in f for f in result.failures)


def test_expected_host_without_a_count_fails_and_is_not_a_zero_gap() -> None:
    result, _ = _run(
        published=(_published(),),
        arrived=_arrived(),
        settings=ModelCaptureArrivalSettings(
            allowed_gap=10, expected_hosts=("lab-workers", "fill-worker")
        ),
    )
    assert result.status is EnumArrivalStatus.FAILED
    assert any("fill-worker" in f for f in result.failures)
    assert [r.host for r in result.rows] == ["lab-workers"]


def test_count_for_another_hour_is_no_count() -> None:
    result, _ = _run(
        published=(_published(start=START - timedelta(hours=1)),),
        arrived=_arrived(),
        settings=SETTINGS,
    )
    assert result.status is EnumArrivalStatus.FAILED
    assert result.rows == ()


def test_unreadable_events_table_fails_the_run() -> None:
    result, _ = _run(
        published=(_published(),),
        arrived=(),
        settings=SETTINGS,
        reader=FakeReader(error=True),
    )
    assert result.status is EnumArrivalStatus.FAILED
    assert result.rows == ()


def test_window_defaults_to_the_last_full_hour() -> None:
    reader = FakeReader()
    handler = HandlerCaptureArrivalCompare(
        reader_factory=lambda: reader,
        settings_loader=lambda: SETTINGS,
        clock=lambda: datetime(2026, 12, 24, 5, 17, 3, tzinfo=UTC),
    )
    result = handler.handle(
        ModelCaptureArrivalCompareRequest(correlation_id=uuid4(), published=())
    )
    assert reader.windows == [
        (datetime(2026, 12, 24, 4, tzinfo=UTC), datetime(2026, 12, 24, 5, tzinfo=UTC))
    ]
    assert result.window_end == datetime(2026, 12, 24, 5, tzinfo=UTC)


def _line(kind: str, at: datetime, content: object, **extra: object) -> str:
    return json.dumps(
        {
            "type": kind,
            "timestamp": at.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "message": {"role": kind, "content": content},
            **extra,
        }
    )


def test_transcript_counts_tool_calls_once_and_only_real_prompts() -> None:
    inside = START + timedelta(minutes=5)
    use = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}
    text = "\n".join(
        [
            _line("assistant", inside, [use]),
            _line("assistant", inside, [use]),  # repeated record
            _line("assistant", END, [{**use, "id": "toolu_2"}]),  # next hour
            _line("user", inside, "do it"),
            _line("user", inside, [{"type": "tool_result", "tool_use_id": "toolu_1"}]),
            _line("user", inside, "injected", isMeta=True),
            _line("user", inside, "summary", isCompactSummary=True),
            "not json",
        ]
    )
    assert count_transcript_hour([text], START, END) == ModelSourceCount(
        source="claude", tool_calls=1, prompts=1
    )


class FakeSecretStore:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def get_secret(self, key: str) -> str:
        self.asked.append(key)
        return "postgresql://reader@db.invalid/events"


def test_reader_address_is_read_through_the_secret_store() -> None:
    store = FakeSecretStore()
    with injected_secret_store(cast(ProtocolSecretStore, store)):
        open_arrived_reader()
    assert store.asked == [reads_source_ref()]
