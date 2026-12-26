# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pick-up wait reading of node_lab_alarm's delegation queue-wait condition (OMN-19132 AC8).

Over a window, the share of delegation runs that waited longer than a bound for their pick-up; past a second
bound it raises the condition's one alarm. The runs are read from the declared delegation decisions exposure, so
every machine's runs count. All bounds and waits here are fixtures of this test.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm.adapters.delegation_pickup_adapters import (
    InMemoryDelegationPickupSource,
)
from omnimarket.nodes.node_lab_alarm.adapters.delegation_receipt_adapters import (
    InMemoryDelegationReceiptSource,
)
from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
    GatedAlarmChannel,
    HandlerAlarmSeverityRoute,
    load_alarm_severity_table,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_queue_wait import (
    HandlerDelegationQueueWait,
    HttpDelegationPickupSource,
    load_pickup_exposure,
)
from omnimarket.nodes.node_lab_alarm.models.model_alarm_severity import (
    EnumAlarmSeverity,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    EnumDelegationQueueWaitOutcome,
    EnumPickupWaitReading,
    ModelDelegationPickupRun,
    ModelDelegationQueueWaitCommand,
    ModelDelegationQueueWaitResult,
    ModelDelegationReceiptReading,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelDelegationPickupWaitSettings,
    ModelDelegationQueueWaitSettings,
)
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

_NOW = datetime(2026, 12, 25, 2, 46, tzinfo=UTC)
_BOUNDS: dict[str, Any] = {
    "window_seconds": 600,
    "wait_above_ms": 30000,
    "share_above": 0.25,
    "timeout_seconds": 5,
    "tenant": "t1",
}


class _Delivery:
    def __init__(self) -> None:
        self.requests: list[ModelLabAlarmDeliveryRequest] = []

    def handle(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        self.requests.append(request)
        return ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=EnumDeliveryOutcome.DELIVERED,
            deliveries=(),
            cleared=(),
            retried=(),
            state_kept=True,
        )


def _runs(*waits: int | None, age_s: int = 60) -> list[ModelDelegationPickupRun]:
    return [
        ModelDelegationPickupRun(
            queue_wait_ms=wait, written_at=_NOW - timedelta(seconds=age_s)
        )
        for wait in waits
    ]


def _handle(
    runs: list[ModelDelegationPickupRun] | None,
    *,
    bounds: dict[str, Any] | None = _BOUNDS,
    receipts: tuple[ModelDelegationReceiptReading, ...] = (),
    delivery: _Delivery | None = None,
    write: bool = True,
) -> ModelDelegationQueueWaitResult:
    settings = ModelDelegationQueueWaitSettings(
        runs_dir="runs",
        recent_window_seconds=900,
        queue_wait_above_ms=30000,
        execution_below_ms=10000,
        pickup_wait=None
        if bounds is None
        else ModelDelegationPickupWaitSettings.model_validate(bounds),
    )
    source = (
        InMemoryDelegationPickupSource(unreadable="projection refused")
        if runs is None
        else InMemoryDelegationPickupSource(runs)
    )
    handler = HandlerDelegationQueueWait(
        settings=settings,
        source=InMemoryDelegationReceiptSource(readings=receipts),
        pickup=source,
        delivery=delivery,
        records=None,
        clock=lambda: _NOW,
    )
    return handler.handle(
        ModelDelegationQueueWaitCommand(correlation_id="c1", write=write)
    )


def test_a_full_service_raises_one_alarm_naming_the_four_figures() -> None:
    delivery = _Delivery()
    result = _handle(_runs(7000, 110000, 190000, 45000), delivery=delivery)
    assert result.outcome is EnumDelegationQueueWaitOutcome.ALARM
    assert result.pickup_reading is EnumPickupWaitReading.OVER
    (request,) = delivery.requests
    (alarm,) = request.alarms
    for figure in (
        "window_seconds=600",
        "runs=4",
        "share=0.750",
        "longest_wait_ms=190000",
    ):
        assert figure in alarm.detail


def test_runs_of_long_execution_still_count_and_runs_outside_the_window_do_not() -> (
    None
):
    result = _handle(_runs(110000, 110000) + _runs(100, 100, 100, age_s=601))
    assert "runs=2" in result.pickup_evidence
    assert result.pickup_reading is EnumPickupWaitReading.OVER


def test_a_share_at_the_bound_is_not_past_it() -> None:
    result = _handle(_runs(110000, 100, 100, 100))
    assert result.pickup_reading is EnumPickupWaitReading.UNDER
    assert result.outcome is EnumDelegationQueueWaitOutcome.OK
    assert result.alarms == ()


def test_the_episode_keeps_one_subject_and_a_later_window_under_it_clears() -> None:
    delivery = _Delivery()
    short_run = ModelDelegationReceiptReading(
        run_id="r1", path="p", queue_wait_ms=244799, execution_duration_ms=9728
    )
    _handle(_runs(110000), delivery=delivery)
    _handle(_runs(120000), receipts=(short_run,), delivery=delivery)
    _handle(_runs(100), delivery=delivery)
    first, second, third = delivery.requests
    assert [a.subject for a in first.alarms] == [a.subject for a in second.alarms]
    assert len(second.alarms) == 1
    assert "run:r1" in second.alarms[0].detail
    assert third.outcome is EnumDeliveryCondition.OK
    assert third.alarms == ()


@pytest.mark.parametrize("runs", [[], _runs(None)])
def test_a_window_with_no_measured_run_neither_raises_nor_clears(
    runs: list[ModelDelegationPickupRun],
) -> None:
    delivery = _Delivery()
    result = _handle(runs, delivery=delivery)
    assert result.pickup_reading is EnumPickupWaitReading.NO_EVIDENCE
    assert result.outcome is EnumDelegationQueueWaitOutcome.NO_EVIDENCE
    assert delivery.requests == []


def test_an_unreadable_reading_is_indeterminate_and_clears_nothing() -> None:
    delivery = _Delivery()
    result = _handle(None, delivery=delivery)
    assert result.pickup_reading is EnumPickupWaitReading.UNREADABLE
    assert result.outcome is EnumDelegationQueueWaitOutcome.INDETERMINATE
    assert [r.outcome for r in delivery.requests] == [
        EnumDeliveryCondition.INDETERMINATE
    ]


def test_without_bounds_the_reading_says_so_and_raises_nothing() -> None:
    result = _handle(_runs(190000, 190000), bounds=None)
    assert result.pickup_reading is EnumPickupWaitReading.NO_BOUND
    assert "no bound" in result.pickup_evidence
    assert result.alarms == ()


@pytest.mark.parametrize(
    "missing", ["window_seconds", "wait_above_ms", "share_above", "tenant"]
)
def test_no_bound_or_window_has_a_default(missing: str) -> None:
    partial = {k: v for k, v in _BOUNDS.items() if k != missing}
    with pytest.raises(ValidationError):
        ModelDelegationPickupWaitSettings.model_validate(partial)


def test_no_number_of_them_is_in_the_contract_or_the_example() -> None:
    package = resources.files("omnimarket.nodes.node_lab_alarm")
    for name in ("contract.yaml", "overlay.example.yaml"):
        text = (package / name).read_text(encoding="utf-8")
        parsed = yaml.safe_load(text)
        block = parsed.get("delegation_queue_wait") or {}
        assert "pickup_wait" not in block


def test_a_probe_delivers_nothing() -> None:
    delivery = _Delivery()
    _handle(_runs(190000), delivery=delivery, write=False)
    assert delivery.requests == []


def test_the_source_pages_through_the_severity_router() -> None:
    source = load_alarm_severity_table().source("delegation_queue_wait")
    assert source.severity is EnumAlarmSeverity.PAGE


def _source(handler: Any) -> HttpDelegationPickupSource:
    return HttpDelegationPickupSource(
        url_reader=lambda: "http://projection.invalid",
        exposure=load_pickup_exposure(),
        tenant="t1",
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )


def test_the_declared_exposure_is_read_and_only_real_runs_count(tmp_path: Path) -> None:
    seen: list[str] = []
    stamp = _NOW.isoformat()

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        rows = [
            {"queue_wait_ms": 110000, "written_at": stamp, "data_source": "real"},
            {"queue_wait_ms": 1, "written_at": stamp, "data_source": "experiment"},
        ]
        return httpx.Response(
            200, content=json.dumps({"rows": rows, "truncated": False})
        )

    page = _source(answer).read(_NOW - timedelta(seconds=600))
    assert [r.queue_wait_ms for r in page.runs] == [110000]
    assert page.partial is False
    assert "/projection/onex.snapshot.projection.delegation.decisions.v1" in seen[0]
    assert "tenant=t1" in seen[0]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503, json={"error": "x"}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"rows": [{"written_at": "never"}]}),
    ],
)
def test_a_refused_or_malformed_read_is_unreadable(response: httpx.Response) -> None:
    from omnimarket.nodes.node_lab_alarm.protocols import (
        DelegationPickupUnreadableError,
    )

    with pytest.raises(DelegationPickupUnreadableError):
        _source(lambda _request: response).read(_NOW)


def test_one_episode_posts_once_and_clears_once_through_the_real_router() -> None:
    channel = InMemoryAlarmChannel()
    gate = GatedAlarmChannel(channel)
    deliver_root = resources.files("omnimarket.nodes.node_lab_alarm_deliver_effect")
    overlay = ModelDeliveryOverlay.model_validate(
        yaml.safe_load(
            (deliver_root / "overlay.example.yaml").read_text(encoding="utf-8")
        )
    )
    router = HandlerAlarmSeverityRoute(
        table=load_alarm_severity_table(),
        gate=gate,
        channel=channel,
        inner=HandlerLabAlarmDeliver(
            overlay=overlay,
            channel=gate,
            ledger=InMemoryAlarmLedger(),
            state=InMemoryDeliveryState(),
            clock=lambda: _NOW,
        ),
        digest=InMemoryDeliveryState(),
        clock=lambda: _NOW,
    )
    posted: list[int] = []
    for waits in ((110000,), (190000,), (100,), (100,)):
        _handle(_runs(*waits), delivery=router)
        posted.append(len(channel.posts))
    assert posted == [1, 1, 2, 2]
