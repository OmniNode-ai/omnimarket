# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The probe-failed-twice condition of node_lab_alarm (OMN-28605).

Golden: the verdicts the bus probe judge publishes, folded into board probe result rows, alarm once when the two
newest verdicts of one probe are FAIL, and the alarm names the check id, the tenant id and the reason; a third
failure posts nothing new. A passing verdict between two failures raises none, and a passing verdict after an alarm
ends the episode. Error: an unreadable or cut-off page is INDETERMINATE, never ALARM and never OK. The HTTP source
reads the exposure the contract names, and the CLI verb reaches the handler and is schedulable.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import cast
from uuid import uuid4

import httpx
import pytest
import yaml

from omnimarket.models.delegation_bus_probe import encode_probe_correlation_id
from omnimarket.nodes.node_delegation_bus_probe_judge_effect.handlers.handler_delegation_bus_probe_judge import (
    HandlerDelegationBusProbeJudge,
)
from omnimarket.nodes.node_delegation_bus_probe_judge_effect.models import (
    ModelDelegationBusProbeTerminal,
)
from omnimarket.nodes.node_lab_alarm import (
    runtime_lab_alarm,
)
from omnimarket.nodes.node_lab_alarm import (
    runtime_lab_alarm_conditions as conditions,
)
from omnimarket.nodes.node_lab_alarm.adapters import routed_delivery_adapters
from omnimarket.nodes.node_lab_alarm.handlers.handler_probe_failed_twice import (
    HandlerProbeFailedTwice,
    HttpProbeVerdictSource,
    events_for,
    load_rules,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_probe_failed_twice import (
    EnumProbeFailedTwiceOutcome,
    ModelProbeFailedTwiceCommand,
    ModelProbeVerdictPage,
    ModelProbeVerdictRow,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import ProbeVerdictsUnreadableError
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    run_probe_failed_twice,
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

_SRC = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_T0 = datetime(2026, 12, 27, 6, 45, tzinfo=UTC)
_TENANT = "example-tenant"
_CHECK = "delegation-bus-probe"
_FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"
_COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"


def _verdict(minute: int, *, passed: bool) -> ModelProbeVerdictRow:
    """One row as the projection holds it, built from what the judge publishes for a terminal."""
    issued = _T0 + timedelta(minutes=minute)
    body: dict[str, object] = {
        "correlation_id": str(encode_probe_correlation_id(issued)),
        "tenant_id": _TENANT,
        "_topic": _COMPLETED if passed else _FAILED,
        "_observed_at": issued + timedelta(seconds=5),
    }
    if passed:
        body.update(content="pong", quality_passed=True, latency_ms=900)
    else:
        body.update(content="", failure_reason="route refused:\n no backend")
    result = HandlerDelegationBusProbeJudge().handle(
        ModelDelegationBusProbeTerminal.model_validate(body)
    )
    assert result is not None
    return ModelProbeVerdictRow.model_validate(result.model_dump(mode="json"))


class _Source:
    def __init__(self) -> None:
        self.rows: list[ModelProbeVerdictRow] = []
        self.unreadable = ""

    def read(self) -> ModelProbeVerdictPage:
        if self.unreadable:
            raise ProbeVerdictsUnreadableError(self.unreadable)
        return ModelProbeVerdictPage(rows=tuple(self.rows))


class _Rig:
    def __init__(self) -> None:
        self.source = _Source()
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (
                        _SRC / "node_lab_alarm_deliver_effect/overlay.example.yaml"
                    ).read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=self.ledger,
            state=InMemoryDeliveryState(),
            clock=lambda: _T0,
        )
        self.handler = HandlerProbeFailedTwice(
            rules=load_rules(), source=self.source, delivery=delivery
        )

    def tick(self, *verdicts: ModelProbeVerdictRow, write: bool = True):
        self.source.rows.extend(verdicts)
        return self.handler.handle(
            ModelProbeFailedTwiceCommand(correlation_id=str(uuid4()), write=write)
        )


def test_two_failures_in_a_row_raise_one_alarm_naming_check_tenant_and_reason() -> None:
    rig = _Rig()
    assert rig.tick(_verdict(0, passed=False)).outcome is EnumProbeFailedTwiceOutcome.OK
    assert rig.channel.posts == []

    result = rig.tick(_verdict(15, passed=False))

    assert result.outcome is EnumProbeFailedTwiceOutcome.ALARM
    assert len(result.alarms) == 1
    for part in (_CHECK, _TENANT, "terminal-failed", "route refused: no backend"):
        assert part in result.alarms[0]
    assert len(rig.channel.posts) == 1
    assert len(rig.ledger.rows) == 1

    rig.tick(_verdict(30, passed=False))
    assert len(rig.channel.posts) == 1


def test_a_pass_between_two_failures_raises_none() -> None:
    rig = _Rig()
    for minute, passed in ((0, False), (15, True), (30, False)):
        result = rig.tick(_verdict(minute, passed=passed))
        assert result.outcome is EnumProbeFailedTwiceOutcome.OK
    assert rig.channel.posts == []
    assert rig.ledger.rows == []


def test_a_pass_ends_the_episode_and_two_more_failures_alarm_again() -> None:
    rig = _Rig()
    rig.tick(_verdict(0, passed=False), _verdict(15, passed=False))
    rig.tick(_verdict(30, passed=True))
    sent = len(rig.channel.posts)
    rig.tick(_verdict(45, passed=False), _verdict(60, passed=False))
    assert len(rig.channel.posts) == sent + 1


def test_failures_of_two_tenants_are_not_one_run_of_failures() -> None:
    rig = _Rig()
    first = _verdict(0, passed=False)
    other = _verdict(15, passed=False)
    other = other.model_copy(
        update={
            "evidence_items": tuple(
                item.replace(_TENANT, "other-tenant") for item in other.evidence_items
            )
        }
    )
    assert rig.tick(first, other).outcome is EnumProbeFailedTwiceOutcome.OK


def test_a_probe_tick_delivers_nothing() -> None:
    rig = _Rig()
    result = rig.tick(
        _verdict(0, passed=False), _verdict(15, passed=False), write=False
    )
    assert result.outcome is EnumProbeFailedTwiceOutcome.ALARM
    assert rig.channel.posts == []


@pytest.mark.parametrize("case", ["unreadable", "no-verdicts"])
def test_a_page_that_cannot_answer_is_indeterminate(case: str) -> None:
    rig = _Rig()
    if case == "unreadable":
        rig.source.unreadable = "projection-read-http-503"
    result = rig.tick()
    assert result.outcome is EnumProbeFailedTwiceOutcome.INDETERMINATE
    assert result.reasons
    assert rig.channel.posts == []


def test_events_are_declared_in_the_contract() -> None:
    contract = yaml.safe_load(
        (_SRC / "node_lab_alarm/contract.yaml").read_text(encoding="utf-8")
    )
    topics = load_topics()
    emitted = [topic for topic, _ in events_for(_Rig().tick(), topics)]
    assert emitted
    assert set(emitted) <= set(contract["externally_consumed_topics"])


def test_the_http_source_reads_the_board_probe_results_exposure() -> None:
    row = _verdict(0, passed=False).model_dump(mode="json")
    seen: list[str] = []

    def _answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(
            200, json={"rows": [{**row, "source_offset": 1}], "truncated": False}
        )

    page = HttpProbeVerdictSource(
        url_reader=lambda: "http://example-host",
        exposure="onex.snapshot.projection.board-probe-results.v1",  # onex-topic-allow: projection snapshot exposure read over the projection API
        timeout_seconds=1,
        max_pages=1,
        transport=httpx.MockTransport(_answer),
    ).read()
    assert seen == ["/projection/onex.snapshot.projection.board-probe-results.v1"]
    assert page.rows[0].check_id == _CHECK


def _cursor_walk(
    *pages: tuple[ModelProbeVerdictRow, ...],
) -> httpx.MockTransport:
    """The projection's ascending walk: oldest page first, a cursor while rows remain."""

    def _answer(request: httpx.Request) -> httpx.Response:
        index = int(request.url.params.get("since", "0"))
        more = index + 1 < len(pages)
        return httpx.Response(
            200,
            json={
                "rows": [row.model_dump(mode="json") for row in pages[index]],
                "truncated": more,
                "next_cursor": str(index + 1) if more else None,
            },
        )

    return httpx.MockTransport(_answer)


def _http_source(
    transport: httpx.BaseTransport, *, max_pages: int = 10
) -> HttpProbeVerdictSource:
    return HttpProbeVerdictSource(
        url_reader=lambda: "http://example-host",
        exposure="onex.snapshot.projection.board-probe-results.v1",  # onex-topic-allow: projection snapshot exposure read over the projection API
        timeout_seconds=1,
        max_pages=max_pages,
        transport=transport,
    )


def _judged(source: HttpProbeVerdictSource):
    return HandlerProbeFailedTwice(
        rules=load_rules(), source=source, delivery=None
    ).handle(ModelProbeFailedTwiceCommand(correlation_id=str(uuid4())))


def _served_only(
    transport: httpx.MockTransport,
) -> httpx.MockTransport:
    """Answer only the exposure the board probe results node declares; any other name is a 404."""
    contract = yaml.safe_load(
        (_SRC / "node_projection_board_probe_results/contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    path = f"/projection/{contract['projection_api']['topic']}"

    def _answer(request: httpx.Request) -> httpx.Response:
        if request.url.path != path:
            return httpx.Response(404)
        return transport.handle_request(request)

    return httpx.MockTransport(_answer)


def test_failures_past_the_oldest_page_are_read() -> None:
    old = (_verdict(0, passed=True), _verdict(15, passed=True))
    new = (_verdict(30, passed=False), _verdict(45, passed=False))
    result = _judged(_http_source(_cursor_walk(old, new)))
    assert result.outcome is EnumProbeFailedTwiceOutcome.ALARM
    assert len(result.alarms) == 1


def test_a_row_served_twice_is_one_failure() -> None:
    failed = _verdict(0, passed=False)
    result = _judged(_http_source(_cursor_walk((failed,), (failed,))))
    assert result.outcome is EnumProbeFailedTwiceOutcome.OK


def test_a_walk_that_does_not_end_is_indeterminate() -> None:
    pages = tuple((_verdict(minute, passed=False),) for minute in (0, 15, 30))
    result = _judged(_http_source(_cursor_walk(*pages), max_pages=2))
    assert result.outcome is EnumProbeFailedTwiceOutcome.INDETERMINATE
    assert result.reasons == ("projection-walk-page-cap",)
    assert result.alarms == ()


def test_a_tenant_no_longer_probed_does_not_alarm() -> None:
    rig = _Rig()
    retired = tuple(
        row.model_copy(
            update={
                "evidence_items": tuple(
                    item.replace(_TENANT, "retired-tenant")
                    for item in row.evidence_items
                )
            }
        )
        for row in (_verdict(0, passed=False), _verdict(15, passed=False))
    )
    result = rig.tick(*retired, _verdict(24 * 60, passed=True))
    assert result.outcome is EnumProbeFailedTwiceOutcome.OK
    assert rig.channel.posts == []


def test_the_runner_builds_its_own_reader_and_delivery(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    node = _SRC / "node_lab_alarm"
    raw = yaml.safe_load((node / "overlay.example.yaml").read_text(encoding="utf-8"))
    raw["bus"]["backend"] = "runtime"
    raw["alarm_delivery"] = {"enabled": True}
    delivery_raw = yaml.safe_load(
        (_SRC / "node_lab_alarm_deliver_effect/overlay.example.yaml").read_text(
            encoding="utf-8"
        )
    )
    parts = routed_delivery_adapters._Parts(
        InMemoryAlarmChannel(),
        InMemoryAlarmLedger(),
        InMemoryDeliveryState(),
        InMemoryDeliveryState(),
    )
    transport = _served_only(
        _cursor_walk((_verdict(0, passed=False),), (_verdict(15, passed=False),))
    )
    monkeypatch.setattr(routed_delivery_adapters, "_parts", lambda *_: parts)
    monkeypatch.setattr(
        conditions,
        "load_delivery_overlay",
        lambda: ModelDeliveryOverlay.model_validate(delivery_raw),
    )
    monkeypatch.setattr(
        conditions, "_projection_api_url", lambda: "http://example-host"
    )
    monkeypatch.setattr(
        conditions,
        "HttpProbeVerdictSource",
        partial(HttpProbeVerdictSource, transport=transport),
    )

    code = run_probe_failed_twice(
        "probe-failed-twice", overlay=ModelLabAlarmOverlay.model_validate(raw)
    )

    assert code == 2
    assert "DELIVERY " in capsys.readouterr().out
    assert len(cast(InMemoryAlarmChannel, parts.channel).posts) == 1


def test_the_verb_is_schedulable_and_reaches_the_handler(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert "probe-failed-twice" in SCHEDULABLE_VERBS
    rig = _Rig()
    rig.source.rows.extend([_verdict(0, passed=False), _verdict(15, passed=False)])
    code = run_probe_failed_twice("probe-failed-twice", handler=rig.handler)
    assert code == 2
    assert "PROBE-FAILED-TWICE outcome=ALARM" in capsys.readouterr().out
    assert len(rig.channel.posts) == 1


@pytest.mark.parametrize("verb", ["probe-failed-twice", "probe-failed-twice-probe"])
def test_the_cli_verb_is_parsed_and_dispatched(
    verb: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []
    default_path: list[str] = []
    overlay = cast(ModelLabAlarmOverlay, object())
    monkeypatch.setattr(runtime_lab_alarm, "load_overlay", lambda: overlay)
    monkeypatch.setattr(
        runtime_lab_alarm, "run", lambda name, *_, **__: default_path.append(name) or 0
    )
    monkeypatch.setattr(
        conditions,
        "run_probe_failed_twice",
        lambda name, **_: called.append(name) or 0,
    )
    assert runtime_lab_alarm.main([verb]) == 0
    assert default_path == []
    assert called == [verb]


def test_inmemory_overlay_is_refused_with_no_projection(
    capsys: pytest.CaptureFixture[str],
) -> None:
    overlay = ModelLabAlarmOverlay.model_validate(
        yaml.safe_load(
            (_SRC / "node_lab_alarm/overlay.example.yaml").read_text(encoding="utf-8")
        )
    )
    assert overlay.bus.backend == "inmemory"
    code = run_probe_failed_twice("probe-failed-twice", overlay=overlay)
    assert code == 1
    assert "LAB-ALARM-REFUSED probe_failed_twice" in capsys.readouterr().err
