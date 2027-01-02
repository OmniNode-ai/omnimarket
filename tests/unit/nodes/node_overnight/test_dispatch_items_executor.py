# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Unit tests for dispatch_items executor path (OMN-8406).

Covers:
- Each skill dispatch_item is run as one delegated session, never as a process
  started by this node.
- A session that fails, times out or cannot be sent causes phase failure.
- dry_run, non-skill modes and an empty skill_or_command start no session.
- halt_on_failure and the phase timeout reach the session.
- The bus session sends the typed delegation request and reads its receipt.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from omnibase_core.models.overseer import ModelDispatchItem

from omnimarket.models.delegation.model_delegation_target import (
    ModelDelegationTargetRequest,
    ModelDelegationTargetResult,
)
from omnimarket.nodes.node_overnight.handlers.handler_overnight import (
    EnumOvernightStatus,
    EnumPhase,
    HandlerOvernight,
    ModelOvernightCommand,
    _execute_dispatch_items,
)
from omnimarket.nodes.node_overnight.models.model_overnight_contract import (
    ModelOvernightContract,
    ModelOvernightPhaseSpec,
)


@pytest.fixture(autouse=True)
def no_process_may_start() -> Iterator[None]:
    """A model call put back as a process started here fails every test below."""
    started: list[object] = []

    def refuse(*args: object, **kwargs: object) -> None:
        started.append(args)
        raise OSError("node_overnight started a process")

    with (
        patch.object(subprocess, "Popen", refuse),
        patch.object(asyncio, "create_subprocess_exec", refuse),
        patch.object(asyncio, "create_subprocess_shell", refuse),
    ):
        yield
    assert started == [], "node_overnight started a process"


class FakeSession:
    """Answers each skill with the next scripted status or exception."""

    def __init__(self, *outcomes: str | Exception) -> None:
        self.outcomes = list(outcomes) or ["completed"]
        self.calls: list[tuple[str, float]] = []

    def run(self, skill: str, timeout_seconds: float) -> ModelDelegationTargetResult:
        self.calls.append((skill, timeout_seconds))
        outcome = self.outcomes[min(len(self.calls), len(self.outcomes)) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return ModelDelegationTargetResult.model_validate(
            {
                "request_id": uuid4(),
                "target": "claude-code",
                "status": outcome,
                "exit_code": 0 if outcome == "completed" else 1,
                "detail": "" if outcome == "completed" else "skill not found",
            }
        )


def _make_contract_with_skill(
    phase_name: str,
    skill: str | None,
    dispatch_mode: str = "skill",
    halt_on_failure: bool = True,
) -> ModelOvernightContract:
    item = ModelDispatchItem(
        theme_id="test-item-1",
        title="Test dispatch item",
        target_repo="omnimarket",
        dispatch_mode=dispatch_mode,  # type: ignore[arg-type]
        skill_or_command=skill,
        priority="P1",
    )
    return ModelOvernightContract(
        session_id="test-dispatch-items",
        created_at=datetime.now(tz=UTC),
        phases=(
            ModelOvernightPhaseSpec(
                phase_name=phase_name,
                timeout_seconds=60,
                halt_on_failure=halt_on_failure,
                dispatch_items=(item,),
            ),
        ),
    )


def _run(
    session: FakeSession,
    items: tuple[object, ...],
    *,
    dry_run: bool = False,
    **kwargs: Any,
) -> tuple[bool, str | None]:
    command = ModelOvernightCommand(correlation_id="test", dry_run=dry_run)
    return _execute_dispatch_items(items, command, run_skill=session.run, **kwargs)


def _items(skill: str | None, mode: str = "skill") -> tuple[object, ...]:
    return (
        _make_contract_with_skill("merge_sweep", skill, mode).phases[0].dispatch_items
    )


def test_execute_dispatch_items_dry_run_starts_no_session() -> None:
    session = FakeSession()

    assert _run(session, _items("onex:merge_sweep"), dry_run=True) == (True, None)
    assert session.calls == []


def test_execute_dispatch_items_non_skill_mode_is_skipped() -> None:
    session = FakeSession()

    assert _run(session, _items(None, "blocked_on_human")) == (True, None)
    assert session.calls == []


def test_execute_dispatch_items_empty_skill_returns_failure() -> None:
    session = FakeSession()

    success, error = _run(session, _items(None))

    assert success is False
    assert error is not None
    assert "skill_or_command is empty" in error
    assert session.calls == []


def test_execute_dispatch_items_completed_session_is_success() -> None:
    session = FakeSession("completed")

    assert _run(session, _items("onex:merge_sweep"), timeout_seconds=120) == (
        True,
        None,
    )
    assert session.calls == [("onex:merge_sweep", 120)]


@pytest.mark.parametrize("status", ["failed", "timed_out", "duplicate"])
def test_execute_dispatch_items_session_not_completed_is_failure(status: str) -> None:
    success, error = _run(FakeSession(status), _items("bogus:nonexistent_skill"))

    assert success is False
    assert error is not None
    assert "bogus:nonexistent_skill" in error
    assert status in error
    assert "skill not found" in error


def test_execute_dispatch_items_no_receipt_in_time_is_failure() -> None:
    success, error = _run(FakeSession(TimeoutError()), _items("onex:slow_skill"))

    assert success is False
    assert error is not None
    assert "timed out" in error


@pytest.mark.parametrize(("halt", "attempts"), [(True, 1), (False, 2)])
def test_execute_dispatch_items_halt_on_failure_decides_continuation(
    halt: bool, attempts: int
) -> None:
    session = FakeSession(ConnectionError("no broker"), "completed")
    items = _items("onex:skill_a") + _items("onex:skill_b")

    success, error = _run(session, items, halt_on_failure=halt)

    assert success is False
    assert error is not None
    assert "no broker" in error
    assert len(session.calls) == attempts


# ---------------------------------------------------------------------------
# Integration: bogus skill name → phase failure → non-zero result
# Acceptance criterion from OMN-8406: "contract with a bogus skill name
# produces a non-zero exit and emits phase-end with failure metadata."
# ---------------------------------------------------------------------------


def test_bogus_skill_in_contract_causes_phase_failure_and_session_failed() -> None:
    """End-to-end: bogus dispatch_item skill → phase fails → session_status=failed."""
    contract = _make_contract_with_skill(
        "merge_sweep",
        "bogus:nonexistent_skill",
        halt_on_failure=True,
    )

    # Inject a trivially-passing dispatcher for all phases except merge_sweep,
    # which has the bogus dispatch_item. merge_sweep dispatcher itself succeeds
    # (exits normally) but the delegated session fails.
    def ok(
        cmd: ModelOvernightCommand, c: ModelOvernightContract | None
    ) -> tuple[bool, str | None]:
        return True, None

    phase_events: list[dict[str, object]] = []

    def capture_event(topic: str, payload: bytes) -> None:
        import json

        phase_events.append({"topic": topic, "data": json.loads(payload)})

    handler = HandlerOvernight(
        dispatchers={
            EnumPhase.NIGHTLY_LOOP: ok,
            EnumPhase.BUILD_LOOP: ok,
            EnumPhase.MERGE_SWEEP: ok,
            EnumPhase.CI_WATCH: ok,
            EnumPhase.PLATFORM_READINESS: ok,
        },
        event_bus=capture_event,
    )

    bus = FakeBus("failed")

    def factory() -> Any:
        return bus

    result = handler.handle(
        ModelOvernightCommand(
            correlation_id="e2e-bogus-skill",
            overnight_contract=contract,
            dry_run=False,
            skip_nightly_loop=True,
            skip_build_loop=True,
        ),
        dispatch_phases=True,
        skill_bus=factory,
    )

    ((_, envelope),) = bus.published
    assert envelope["payload"]["brief"] == "/bogus:nonexistent_skill"
    assert envelope["payload"]["timeout_seconds"] == 60
    # Acceptance: non-zero outcome (FAILED status)
    assert result.session_status == EnumOvernightStatus.FAILED
    assert "merge_sweep" in result.phases_failed

    # Acceptance: phase-end event emitted with failure metadata
    phase_end_events = [
        e
        for e in phase_events
        if "phase-end" in e["topic"] or "phase-completed" in e["topic"]
    ]
    merge_sweep_end = next(
        (e for e in phase_end_events if e["data"].get("phase") == "merge_sweep"),
        None,
    )
    assert merge_sweep_end is not None, "No phase-end event emitted for merge_sweep"
    assert merge_sweep_end["data"].get("phase_status") == "failed"
    assert merge_sweep_end["data"].get("error_message") is not None


def _discard(topic: str, payload: bytes) -> None:
    return None


class FakeBus:
    """A bus that answers the published request with a receipt for ``status``."""

    def __init__(self, status: str | None) -> None:
        self.status = status
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.subscribed: list[str] = []
        self.closed = False
        self._receive: Callable[[Any], Awaitable[None]] | None = None

    async def start(self) -> None:
        return None

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        self.subscribed.append(topic)
        self._receive = on_message

        async def unsubscribe() -> None:
            return None

        return unsubscribe

    async def publish(self, topic: str, *, key: bytes, value: bytes) -> None:
        envelope = json.loads(value)
        self.published.append((topic, envelope))
        assert self._receive is not None, "published before subscribing"
        if self.status is None:
            return
        # Noise and another run's receipt must both be passed over.
        other = {"request_id": str(uuid4()), "target": "x", "status": "failed"}
        mine = {
            "request_id": envelope["payload"]["request_id"],
            "target": "claude-code",
            "status": self.status,
        }
        for body in (b"not json", json.dumps({"payload": other}).encode()):
            await self._receive(SimpleNamespace(value=body))
        await self._receive(
            SimpleNamespace(value=json.dumps({"payload": mine}).encode())
        )

    async def close(self) -> None:
        self.closed = True


def _run_skill_on(bus: FakeBus, skill: str, timeout: float) -> str:
    handler = HandlerOvernight(event_bus=_discard)

    def factory() -> Any:
        return bus

    return handler._skill_runner(factory)(skill, timeout).status


def test_skill_session_sends_typed_request_and_reads_its_receipt() -> None:
    bus = FakeBus("completed")

    assert _run_skill_on(bus, "onex:merge_sweep", 20000) == "completed"

    ((topic, envelope),) = bus.published
    assert topic.endswith("onex.cmd.omnimarket.delegation-target-execute.v1")
    assert bus.subscribed[0].endswith(
        "onex.evt.omnimarket.delegation-target-completed.v1"
    )
    request = ModelDelegationTargetRequest.model_validate(envelope["payload"])
    assert request.brief == "/onex:merge_sweep"
    assert request.target == "claude-code"
    assert request.call_site == "lab_job"
    assert request.workspace_path == str(Path.cwd())
    assert request.timeout_seconds == 10800
    assert bus.closed


def test_skill_session_times_out_without_a_receipt() -> None:
    bus = FakeBus(None)

    with pytest.raises(TimeoutError):
        _run_skill_on(bus, "onex:merge_sweep", 0.05)

    assert bus.closed
