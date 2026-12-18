# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A job-exit episode no job_tickets entry owns gets its own child ticket before its lane starts (OMN-27880).

The alarm state held 27 open episodes with no table entry. Each refusal used one of the three lane starts a run
may take, so the same three episodes took every slot. Here the lane intake create is an injected fake (the
lane itself files nothing); a stand-in dispatcher records the ticket each started lane carries.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.models.model_lane_intake_create import (
    EnumLaneIntakeFailure,
    ModelLaneIntakeCreated,
    ModelLaneIntakeCreateFailed,
    ModelLaneIntakeCreateRequest,
    ModelLaneIntakeCreateResult,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
)
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
)
from tests.nodes.node_silent_failure_alarm_effect.test_job_exit_brief_checked_omn18603 import (
    _options,
    _wait_for,
)

pytestmark = pytest.mark.unit

UMBRELLAS = ("OMN-17427", "OMN-19998", "OMN-20655")


class FakeIntake:
    """Stands in for HandlerLaneIntakeCreate: records each request, answers from a script."""

    def __init__(self, refuse: EnumLaneIntakeFailure | None = None) -> None:
        self.requests: list[ModelLaneIntakeCreateRequest] = []
        self._refuse = refuse

    async def handle(
        self, request: ModelLaneIntakeCreateRequest
    ) -> ModelLaneIntakeCreateResult:
        self.requests.append(request)
        if self._refuse is not None:
            return ModelLaneIntakeCreateFailed(
                correlation_id=uuid4(), reason=self._refuse, finding_codes=["F-1"]
            )
        return ModelLaneIntakeCreated(
            correlation_id=uuid4(),
            ticket_id=f"OMN-9{len(self.requests):04d}",
            ticket_url="https://example.invalid/ticket",
        )


def _unmapped(
    tmp_path: Path, jobs: int, mapped: dict[str, str] | None = None
) -> tuple[ModelSilentFailureAlarmOptions, Path]:
    options, calls = _options(tmp_path, jobs, dispatch=True)
    return options.model_copy(
        update={
            "job_tickets": mapped or {},
            "job_ticket_state_file": tmp_path / "job-tickets.json",
        }
    ), calls


def _tick(
    options: ModelSilentFailureAlarmOptions, intake: FakeIntake, hours: int = 0
) -> tuple[str, ...]:
    return (
        HandlerSilentFailureAlarm(options, create_ticket=intake.handle)
        .handle(
            ModelSilentFailureAlarmRequest(
                now=HOST_NOW + timedelta(hours=hours), apply=True
            )
        )
        .rows
    )


def _ticket_of(call: str) -> str:
    return call.split("--ticket ")[1].split()[0]


def test_unmapped_job_gets_episode_ticket(tmp_path: Path) -> None:
    options, calls = _unmapped(tmp_path, 1)
    intake = FakeIntake()
    _tick(options, intake)
    [call] = _wait_for(calls, 1)
    [request] = intake.requests
    assert request.parent == "OMN-27751"
    assert request.description.startswith("created-by-lane: silent-failure-alarm")
    assert "\nGate: " in request.description
    assert (request.idempotency_key or "").startswith("ep-")
    assert _ticket_of(call) == "OMN-90001"
    assert _ticket_of(call) not in UMBRELLAS


def test_second_attempt_reuses_ticket(tmp_path: Path) -> None:
    options, calls = _unmapped(tmp_path, 3)
    intake = FakeIntake()
    _tick(options, intake)
    first = _wait_for(calls, 3)
    made = len(intake.requests)
    assert made == 3
    # a later attempt on the same episodes (state says not dispatched) creates nothing new
    state = options.job_state_file
    text = state.read_text().replace('"dispatched":true', '"dispatched":false')
    text = text.replace('"dispatched": true', '"dispatched": false')
    state.write_text(text)
    _tick(options, intake, hours=1)
    _wait_for(calls, 6)
    assert len(intake.requests) == made
    again = [_ticket_of(c) for c in _wait_for(calls, 6)[3:]]
    assert sorted(again) == sorted(_ticket_of(c) for c in first)


def test_refused_create_names_failure_kind(tmp_path: Path) -> None:
    options, calls = _unmapped(tmp_path, 1)
    intake = FakeIntake(refuse=EnumLaneIntakeFailure.GUARD_REFUSED)
    rows = _tick(options, intake)
    assert _wait_for(calls, 0) == []
    [status] = [r for r in rows if "| STATUS |" in r and "dispatched=no" in r]
    assert "guard_refused" in status
    assert not any(u in status for u in UMBRELLAS)


def test_refusal_takes_no_slot(tmp_path: Path) -> None:
    options, calls = _unmapped(tmp_path, 4, mapped={"ai.omninode.job-003": "OMN-26609"})
    intake = FakeIntake(refuse=EnumLaneIntakeFailure.NO_TERMINAL)
    rows = _tick(options, intake)
    [call] = _wait_for(calls, 1)
    assert _ticket_of(call) == "OMN-26609"
    assert "job-003" in call
    refused = [r for r in rows if "| STATUS |" in r and "no_terminal" in r]
    assert len(refused) == 3


def test_no_umbrella_ticket_reaches_lane_runner(tmp_path: Path) -> None:
    options, calls = _unmapped(tmp_path, 3)
    _tick(options, FakeIntake())
    started = [_ticket_of(c) for c in _wait_for(calls, 3)]
    assert len(started) == 3
    assert not set(started) & set(UMBRELLAS)


def test_bus_option_ignores_the_injected_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_silent_failure_alarm_effect import ticket_bus_create

    def _no_bus(_opts: dict[str, object]) -> None:
        raise RuntimeError("no bus in this test")

    monkeypatch.setattr(ticket_bus_create, "_open_bus", _no_bus)
    options, calls = _unmapped(tmp_path, 1)
    intake = FakeIntake()
    # the bus create is named by the options; with no bus to open it refuses and the fake is never asked
    wired = options.model_copy(update={"job_ticket_bus": True})
    rows = _tick(wired, intake)
    assert intake.requests == []
    assert _wait_for(calls, 0) == []
    assert any("| STATUS |" in r and "dispatched=no" in r for r in rows)


@pytest.mark.asyncio
async def test_create_over_bus_runs_lane_intake_create(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from contextlib import asynccontextmanager

    from omnimarket.nodes.node_silent_failure_alarm_effect import (
        ticket_bus_create as job_exit_ticket_bus,
    )

    seen: list[object] = []

    class FakeCaller:
        def __init__(self, bus: object) -> None:
            seen.append(bus)

    class FakeHandler:
        def __init__(self, *, caller: object, topics: object, settings: object) -> None:
            seen.append(settings)

        async def handle(
            self, request: ModelLaneIntakeCreateRequest
        ) -> ModelLaneIntakeCreateResult:
            return ModelLaneIntakeCreated(
                correlation_id=uuid4(), ticket_id="OMN-90100", ticket_url="u"
            )

    @asynccontextmanager
    async def fake_bus(_opts: dict[str, object]):  # type: ignore[no-untyped-def]
        yield "bus"

    monkeypatch.setattr(job_exit_ticket_bus, "_open_bus", fake_bus)
    monkeypatch.setattr(job_exit_ticket_bus, "ScmBusCaller", FakeCaller)
    monkeypatch.setattr(job_exit_ticket_bus, "HandlerLaneIntakeCreate", FakeHandler)
    monkeypatch.setattr(job_exit_ticket_bus, "load_ticket_topics", lambda: "topics")
    options, _ = _unmapped(tmp_path, 1)
    create = job_exit_ticket_bus.create_over_bus(options)
    result = await create(
        ModelLaneIntakeCreateRequest(
            title="t", description="d", requested_by_lane="l", parent="OMN-27751"
        )
    )
    assert isinstance(result, ModelLaneIntakeCreated)
    assert result.ticket_id == "OMN-90100"
    assert seen[0] == "bus"
