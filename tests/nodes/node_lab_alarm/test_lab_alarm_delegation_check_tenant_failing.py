# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation check tenant failing condition of node_lab_alarm (OMN-28022).

Golden: each check tenant the overlay lists is read its own newest page of delegation runs from the decisions
exposure the contract names; a tenant whose newest two judged runs both failed alarms once, and the alarm names
the tenant, the count, the failing step of the newest run and its time; a third failed run posts nothing new. A
judged pass between two failures raises none, and a judged pass after an alarm ends the episode so a later pair
alarms again. Error: a tenant whose source cannot be read, or that has no judged run, is INDETERMINATE and posts
nothing, and never stops the other tenants; a run whose terminal recorded no outcome is not judged. The HTTP
source reads the decisions exposure for the asked tenant alone, and the CLI verb reaches the handler and is
schedulable.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import cast
from uuid import uuid4

import httpx
import pytest
import yaml

from omnimarket.nodes.node_lab_alarm import (
    runtime_lab_alarm_conditions as conditions,
)
from omnimarket.nodes.node_lab_alarm.adapters import routed_delivery_adapters
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_check_tenant_failing import (
    HandlerDelegationCheckTenantFailing,
    events_for,
    load_rules,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_queue_wait import (
    HttpDelegationPickupSource,
    load_pickup_exposure,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_check_tenant import (
    EnumDelegationCheckTenantOutcome,
    ModelDelegationCheckTenantCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    ModelDelegationPickupPage,
    ModelDelegationPickupRun,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import DelegationPickupUnreadableError
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    add_condition_parsers,
    run_delegation_check_tenant_failing,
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
#: The one check tenant the example overlay lists, so the runner test reads the overlay as shipped.
_TENANT = "example-check-tenant"
_STEP = "delegation-terminal-refused"


def _run(minute: int, *, ok: bool | None) -> ModelDelegationPickupRun:
    """One delegation run as the condition judges it: its outcome and when its row was written."""
    return ModelDelegationPickupRun(
        queue_wait_ms=1500,
        written_at=_T0 + timedelta(minutes=minute),
        terminal_ok=ok,
        terminal_failure_cause=_STEP if ok is False else None,
    )


def _served(minute: int, *, ok: bool | None) -> dict[str, object]:
    """The same run as the decisions exposure serves it over the projection API."""
    return {
        "queue_wait_ms": 1500,
        "written_at": (_T0 + timedelta(minutes=minute)).isoformat(),
        "terminal_ok": ok,
        "terminal_failure_cause": _STEP if ok is False else None,
        "data_source": "real",
    }


def _decisions_exposure() -> str:
    """The exposure the lab alarm's contract names for this reading, as node_projection_delegation declares it."""
    contract = yaml.safe_load(
        (_SRC / "node_projection_delegation/contract.yaml").read_text(encoding="utf-8")
    )
    exposure = load_pickup_exposure()
    assert exposure in {
        entry["topic"] for entry in contract["projection_api"]["exposures"]
    }
    return exposure


def _http_source(
    transport: httpx.BaseTransport, *, tenant: str
) -> HttpDelegationPickupSource:
    return HttpDelegationPickupSource(
        url_reader=lambda: "http://example-host",
        exposure=_decisions_exposure(),
        tenant=tenant,
        timeout_seconds=1,
        transport=transport,
    )


def _serving(rows: list[dict[str, object]]) -> httpx.MockTransport:
    """Answer only the decisions exposure path and only the asked tenant; anything else is a 404."""

    def _answer(request: httpx.Request) -> httpx.Response:
        if request.url.path != f"/projection/{_decisions_exposure()}":
            return httpx.Response(404)
        if request.url.params.get("tenant") != _TENANT:
            return httpx.Response(404)
        return httpx.Response(200, json={"rows": rows, "truncated": False})

    return httpx.MockTransport(_answer)


class _Source:
    def __init__(self) -> None:
        self.runs: list[ModelDelegationPickupRun] = []
        self.unreadable = ""

    def read(self, since: datetime) -> ModelDelegationPickupPage:
        if self.unreadable:
            raise DelegationPickupUnreadableError(self.unreadable)
        return ModelDelegationPickupPage(runs=tuple(self.runs))


class _Rig:
    def __init__(self, tenants: tuple[str, ...] = (_TENANT,)) -> None:
        self.sources = {tenant: _Source() for tenant in tenants}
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
        self.handler = HandlerDelegationCheckTenantFailing(
            rules=load_rules(),
            sources=self.sources,
            delivery=delivery,
            clock=lambda: _T0,
        )

    def tick(
        self, *runs: ModelDelegationPickupRun, write: bool = True, tenant: str = _TENANT
    ):
        self.sources[tenant].runs.extend(runs)
        return self.handler.handle(
            ModelDelegationCheckTenantCommand(correlation_id=str(uuid4()), write=write)
        )


def test_delegation_check_repeated_failure_two_failed_runs_post_once_naming_the_tenant_and_the_failing_step() -> (
    None
):
    rig = _Rig()
    assert rig.tick(_run(0, ok=False)).outcome is EnumDelegationCheckTenantOutcome.OK
    assert rig.channel.posts == []

    result = rig.tick(_run(15, ok=False))

    assert result.outcome is EnumDelegationCheckTenantOutcome.ALARM
    assert len(result.alarms) == 1
    for part in (
        _TENANT,
        "failed 2 runs in a row",
        f"failing step: {_STEP}",
        "newest run",
    ):
        assert part in result.alarms[0]
    assert len(rig.channel.posts) == 1
    assert _TENANT in rig.channel.posts[0][1]
    assert _STEP in rig.channel.posts[0][1]
    assert len(rig.ledger.rows) == 1

    rig.tick(_run(30, ok=False))
    assert len(rig.channel.posts) == 1
    assert len(rig.ledger.rows) == 1


def test_delegation_check_repeated_failure_a_pass_between_two_failures_raises_none() -> (
    None
):
    rig = _Rig()
    for minute, ok in ((0, False), (15, True), (30, False)):
        result = rig.tick(_run(minute, ok=ok))
        assert result.outcome is EnumDelegationCheckTenantOutcome.OK
    assert rig.channel.posts == []
    assert rig.ledger.rows == []


def test_delegation_check_repeated_failure_a_pass_after_an_alarm_ends_the_episode_and_a_later_pair_alarms_again() -> (
    None
):
    rig = _Rig()
    rig.tick(_run(0, ok=False), _run(15, ok=False))
    assert len(rig.channel.posts) == 1
    rig.tick(_run(30, ok=True))
    sent = len(rig.channel.posts)
    rig.tick(_run(45, ok=False), _run(60, ok=False))
    assert len(rig.channel.posts) == sent + 1


@pytest.mark.parametrize("quiet", ["no-runs", "unreadable"])
@pytest.mark.parametrize(
    "since_the_alarm",
    [((30, True),), ((30, True), (45, False))],
    ids=["newest-run-passed", "passed-then-failed-once"],
)
def test_delegation_check_repeated_failure_a_pass_ends_the_episode_while_another_tenant_is_undecided(
    quiet: str, since_the_alarm: tuple[tuple[int, bool], ...]
) -> None:
    rig = _Rig(tenants=(_TENANT, "other-check-tenant"))
    if quiet == "unreadable":
        rig.sources["other-check-tenant"].unreadable = "projection-read-http-503"
    rig.tick(_run(0, ok=False), _run(15, ok=False))
    assert len(rig.channel.posts) == 1

    recovery = rig.tick(*(_run(minute, ok=ok) for minute, ok in since_the_alarm))
    assert recovery.outcome is EnumDelegationCheckTenantOutcome.INDETERMINATE
    assert len(rig.channel.posts) == 1

    again = rig.tick(_run(60, ok=False), _run(75, ok=False))
    assert again.outcome is EnumDelegationCheckTenantOutcome.ALARM
    assert len(rig.channel.posts) == 2


@pytest.mark.parametrize("case", ["no-runs", "unreadable"])
def test_delegation_check_repeated_failure_a_tenant_with_no_runs_or_an_unreadable_source_is_indeterminate(
    case: str,
) -> None:
    rig = _Rig()
    if case == "unreadable":
        rig.sources[_TENANT].unreadable = "projection-read-http-503"
    result = rig.tick()
    assert result.outcome is EnumDelegationCheckTenantOutcome.INDETERMINATE
    assert result.alarms == ()
    assert result.reasons
    assert _TENANT in ",".join(result.reasons)
    assert rig.channel.posts == []


def test_delegation_check_repeated_failure_an_unreadable_tenant_never_stops_the_others() -> (
    None
):
    rig = _Rig(tenants=(_TENANT, "other-check-tenant"))
    rig.sources["other-check-tenant"].unreadable = "projection-read-http-503"
    result = rig.tick(_run(0, ok=False), _run(15, ok=False))
    assert result.outcome is EnumDelegationCheckTenantOutcome.ALARM
    assert _TENANT in result.alarms[0]
    assert "other-check-tenant:projection-read-http-503" in result.reasons
    assert len(rig.channel.posts) == 1


def test_delegation_check_repeated_failure_runs_with_no_recorded_outcome_are_not_judged() -> (
    None
):
    rig = _Rig()
    result = rig.tick(_run(0, ok=None), _run(15, ok=False))
    assert result.outcome is EnumDelegationCheckTenantOutcome.OK
    assert result.alarms == ()
    assert rig.channel.posts == []

    judged = _Rig()
    alarm = judged.tick(_run(0, ok=False), _run(15, ok=False), _run(30, ok=None))
    assert alarm.outcome is EnumDelegationCheckTenantOutcome.ALARM


def test_delegation_check_repeated_failure_the_http_source_reads_only_the_decisions_exposure_of_the_asked_tenant() -> (
    None
):
    exposure = _decisions_exposure()
    seen: list[tuple[str, str]] = []

    def _answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.url.params.get("tenant", "")))
        if request.url.path != f"/projection/{exposure}":
            return httpx.Response(404)
        if request.url.params.get("tenant") != _TENANT:
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "rows": [_served(0, ok=False), _served(15, ok=False)],
                "truncated": False,
            },
        )

    transport = httpx.MockTransport(_answer)
    page = _http_source(transport, tenant=_TENANT).read(_T0 - timedelta(days=1))
    assert seen == [(f"/projection/{exposure}", _TENANT)]
    assert tuple(run.terminal_ok for run in page.runs) == (False, False)

    with pytest.raises(DelegationPickupUnreadableError):
        _http_source(transport, tenant="another-check-tenant").read(
            _T0 - timedelta(days=1)
        )


def test_delegation_check_repeated_failure_a_probe_tick_delivers_nothing() -> None:
    rig = _Rig()
    result = rig.tick(_run(0, ok=False), _run(15, ok=False), write=False)
    assert result.outcome is EnumDelegationCheckTenantOutcome.ALARM
    assert result.delivery == ()
    assert rig.channel.posts == []


def test_delegation_check_repeated_failure_events_are_declared_in_the_contract() -> (
    None
):
    contract = yaml.safe_load(
        (_SRC / "node_lab_alarm/contract.yaml").read_text(encoding="utf-8")
    )
    topics = load_topics()
    emitted = [topic for topic, _ in events_for(_Rig().tick(), topics)]
    assert emitted
    assert set(emitted) <= set(contract["externally_consumed_topics"])


def test_delegation_check_repeated_failure_the_runner_builds_its_own_reader_and_delivery(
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
    transport = _serving([_served(0, ok=False), _served(15, ok=False)])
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
        "HttpDelegationPickupSource",
        partial(HttpDelegationPickupSource, transport=transport),
    )

    code = run_delegation_check_tenant_failing(
        "delegation-check-tenant-failing",
        overlay=ModelLabAlarmOverlay.model_validate(raw),
    )

    assert code == 2
    assert "DELIVERY " in capsys.readouterr().out
    assert len(cast(InMemoryAlarmChannel, parts.channel).posts) == 1


def test_delegation_check_repeated_failure_the_verb_is_schedulable_and_reaches_the_handler(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert "delegation-check-tenant-failing" in SCHEDULABLE_VERBS
    rig = _Rig()
    rig.sources[_TENANT].runs.extend([_run(0, ok=False), _run(15, ok=False)])
    code = run_delegation_check_tenant_failing(
        "delegation-check-tenant-failing", handler=rig.handler
    )
    assert code == 2
    assert "DELEGATION-CHECK-TENANT-FAILING outcome=ALARM" in capsys.readouterr().out
    assert len(rig.channel.posts) == 1


@pytest.mark.parametrize(
    "verb", ["delegation-check-tenant-failing", "delegation-check-tenant-failing-probe"]
)
def test_delegation_check_repeated_failure_the_cli_verb_is_parsed_and_dispatched(
    verb: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    parser = argparse.ArgumentParser()
    add_condition_parsers(parser.add_subparsers(dest="verb"))
    args = parser.parse_args([verb])
    called: list[str] = []
    monkeypatch.setattr(
        conditions,
        "run_delegation_check_tenant_failing",
        lambda name, **_: called.append(name) or 0,
    )
    overlay = cast(ModelLabAlarmOverlay, object())
    assert conditions.run_condition_verb(args.verb, args.fault, overlay=overlay) == 0
    assert called == [verb]
