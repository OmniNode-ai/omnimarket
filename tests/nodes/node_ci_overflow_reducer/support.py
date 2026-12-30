# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builders for the checks of node_ci_overflow_reducer.

Every number here is a TEST VALUE: the reducer takes each limit from its events and holds none
of its own. Host, repository and job names are made up. The node and its records are loaded
when a check runs, so a missing node fails each check with a named message.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, timedelta
from importlib import import_module
from typing import Any
from uuid import UUID

import pytest

NODE_MODULE = (
    "omnimarket.nodes.node_ci_overflow_reducer.handlers.handler_ci_overflow_reducer"
)
RECORD_MODULE = "omnimarket.models.ci_overflow"

REPOSITORY = "example-org/alpha"
JOB_KEY = "unit"
CORRELATION = UUID("22222222-2222-2222-2222-222222222222")
HEAD = "a" * 40
TESTED = "b" * 40

START_LIMIT = 120
FINISH_LIMIT = 600
CALLER_GONE = 90
LIFETIME_MINUTES = 1500
KEEP_MINUTES = 60
HOLD = 600
AGE = 60
MIN_HOSTS = 2
DAY_LIMIT = 5
PRICE = 5000


def at(hour: int, minute: int = 0, second: int = 0, day: int = 27) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=UTC)


NOON = at(12)
SEEN = at(11, 59, 55)
SINCE = at(11, 40)
ASKED = at(11, 59, 58)


class _Lazy:
    """Attribute access on a module that is imported only when a check asks for it."""

    def __init__(self, module: str) -> None:
        self._module = module

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        try:
            # The node first: without it a record of the decision node, which lacks the
            # reducer's new fields, would fail with a type error instead of this message.
            import_module(NODE_MODULE)
            module = import_module(self._module)
        except ModuleNotFoundError as error:
            pytest.fail(f"node_ci_overflow_reducer is missing: {error}")
        if not hasattr(module, name):
            pytest.fail(f"node_ci_overflow_reducer is missing {self._module}.{name}")
        return getattr(module, name)


R = _Lazy(RECORD_MODULE)
N = _Lazy(NODE_MODULE)


def v7(asked_at: datetime, name: str) -> UUID:
    """A version 7 UUID whose first 48 bits are asked_at in whole milliseconds."""
    millis = (asked_at - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)
    rest = int.from_bytes(hashlib.sha256(name.encode()).digest()[:10], "big")
    value = (
        (millis << 80)
        | (0x7 << 76)
        | (((rest >> 62) & 0xFFF) << 64)
        | (0b10 << 62)
        | (rest & ((1 << 62) - 1))
    )
    return UUID(int=value)


def job(**changed: Any) -> Any:
    values: dict[str, Any] = {
        "repository": REPOSITORY,
        "job_key": JOB_KEY,
        "workflow_file": "outside-unit.yml",
        "report_prefix": "unit-report",
    }
    values.update(changed)
    return R.ModelOverflowJob(**values)


def ask(
    name: str = "q1",
    run: int = 100,
    attempt: int = 1,
    asked: datetime = ASKED,
    **changed: Any,
) -> Any:
    values: dict[str, Any] = {
        "ask_id": v7(asked, f"{name}/{run}/{attempt}"),
        "repository": REPOSITORY,
        "job_key": JOB_KEY,
        "pull_request": 7,
        "workflow_run_id": run,
        "workflow_run_attempt": attempt,
        "asked_at": asked,
        "is_pull_request": True,
        "is_same_repository": True,
        "is_draft": False,
        "ref": "refs/pull/7/merge",
        "head_commit": HEAD,
        "tested_commit": TESTED,
    }
    values.update(changed)
    return R.ModelOverflowAsk(**values)


def terms(**changed: Any) -> Any:
    values: dict[str, Any] = {
        "runner_hosts": ("A", "B", "C"),
        "min_hosts": MIN_HOSTS,
        "load_bar": 1.5,
        "pressure_bar": 60.0,
        "max_age_seconds": AGE,
    }
    values.update(changed)
    return R.ModelOverflowTerms(**values)


def host(
    name: str,
    over: bool,
    seen: datetime = SEEN,
    measured: datetime | None = None,
) -> Any:
    return R.ModelOverflowHost(
        host=name, is_over=over, seen_at=seen, measured_at=measured or seen
    )


def load(
    *hosts: Any,
    since: datetime | None = None,
    recovery: datetime | None = None,
    judged: datetime | None = None,
    used: Any = None,
    measured: dict[str, datetime] | None = None,
) -> Any:
    kept = {entry.host: entry.measured_at for entry in hosts}
    kept.update(measured or {})
    return R.ModelOverflowLoad(
        hosts=tuple(sorted(hosts, key=lambda entry: entry.host)),
        overtaxed_since=since,
        last_recovery_at=recovery,
        terms=used if used is not None else (terms() if hosts or measured else None),
        judged_at=judged,
        measured=tuple(
            R.ModelOverflowMeasured(host=name, measured_at=kept[name])
            for name in sorted(kept)
        ),
    )


def busy_load(since: datetime | None = SINCE, **changed: Any) -> Any:
    return load(host("A", True), host("B", True), since=since, **changed)


def backlog(held: int | None = 0, read: str = "complete") -> Any:
    return R.ModelOverflowBacklog(
        read=R.EnumOverflowRead(read), held_up_runs=None if read == "failed" else held
    )


def decision(
    question: Any,
    goes: bool = True,
    reason: str = "machines_overloaded",
    with_job: Any = "approved",
    since: datetime | None = SINCE,
    used: Any = None,
) -> Any:
    if with_job == "approved":
        with_job = job() if goes else None
    return R.ModelOverflowDecision(
        ask_id=question.ask_id,
        goes=goes,
        reason=R.EnumOverflowReason(reason),
        job=with_job,
        overload=R.EnumOverflowSignal.OVER,
        held_up=R.EnumOverflowSignal.FREE,
        day_limit=DAY_LIMIT,
        overtaxed_since=since,
        terms=used if used is not None else terms(),
    )


def seen(
    question: Any,
    status: str = "in_progress",
    run_id: int = 7,
    attempt: int = 1,
    minutes: int = 4,
    **changed: Any,
) -> Any:
    values: dict[str, Any] = {
        "ask_id": question.ask_id,
        "run_id": run_id,
        "attempt": attempt,
        "status": R.EnumOverflowRunStatus(status),
        "minutes": minutes,
        "repository": REPOSITORY,
        "workflow_path": ".github/workflows/outside-unit.yml",
        "event": "workflow_dispatch",
        "head_commit": HEAD,
    }
    values.update(changed)
    return R.ModelOverflowSeenRun(**values)


RESERVED_PHASES = ("reserved", "started", "running", "ended", "accepted", "gave_up")


def record(phase: str = "asked", question: Any = None, **changed: Any) -> Any:
    """A record in one phase, with the fields that phase has on the way there."""
    question = question or ask()
    reserved_at = changed.get("reserved_at", at(11, 59, 0))
    reserved = phase in RESERVED_PHASES
    values: dict[str, Any] = {
        "ask": question,
        "phase": R.EnumOverflowPhase(phase),
        "reason": None,
        "asked_from": question.asked_at,
        "last_asked_at": at(11, 59, 45),
        "backlog": backlog(),
        "decision": decision(question) if reserved else None,
        "reserved_at": reserved_at if reserved else None,
        "reserved_on": reserved_at.date() if reserved else None,
        "expires_at": reserved_at + timedelta(seconds=START_LIMIT)
        if reserved
        else None,
        "running_at": at(11, 59, 30) if phase == "running" else None,
        "closed_at": None,
        "own_run": None,
    }
    if phase in ("running", "ended", "accepted"):
        status = "in_progress" if phase == "running" else "success"
        values["own_run"] = seen(question, status)
    if phase in ("accepted", "gave_up", "stayed"):
        values["closed_at"] = at(11, 59, 50)
    values.update(changed)
    if isinstance(values["reason"], str):
        values["reason"] = R.EnumOverflowReason(values["reason"])
    return R.ModelOverflowRecord(**values)


def day(
    runs: int = 0, cost: int = 0, closed: int = 0, on: date = date(2026, 12, 27)
) -> Any:
    return R.ModelOverflowDay(
        day=on, runs=runs, estimated_micro_usd=cost, closed_estimated_micro_usd=closed
    )


def state(
    *records: Any, with_load: Any = None, today: Any = None, floor: Any = None
) -> Any:
    return R.ModelOverflowState(
        entity_id="ci_overflow",
        load=with_load if with_load is not None else busy_load(),
        records=tuple(records),
        today=today if today is not None else day(),
        asked_floor=floor,
    )


def _event(model: str, kind: str, when: datetime, **fields: Any) -> Any:
    return getattr(R, model)(
        kind=kind,
        entity_id="ci_overflow",
        correlation_id=CORRELATION,
        at=when,
        **fields,
    )


def host_reported(
    name: str,
    load_per_core: float = 2.0,
    when: datetime = NOON,
    seen_at: datetime | None = None,
    pressure: float | None = None,
    used: Any = None,
) -> Any:
    return _event(
        "ModelHostReported",
        "host_reported",
        when,
        host=name,
        seen_at=seen_at or when,
        load_per_core=load_per_core,
        cpu_pressure=pressure,
        terms=used if used is not None else terms(),
    )


def asked(question: Any, when: datetime = NOON, **changed: Any) -> Any:
    values: dict[str, Any] = {
        "start_limit_seconds": START_LIMIT,
        "max_age_seconds": AGE,
    }
    values.update(changed)
    return _event("ModelAsked", "asked", when, ask=question, **values)


def backlog_read(question: Any, reading: Any = None, when: datetime = NOON) -> Any:
    return _event(
        "ModelBacklogRead",
        "backlog_read",
        when,
        ask_id=question.ask_id,
        backlog=reading if reading is not None else backlog(),
    )


def decided(
    question: Any, when: datetime = NOON, what: Any = None, **changed: Any
) -> Any:
    values: dict[str, Any] = {
        "mode": R.EnumOverflowMode.ON,
        "day_limit": DAY_LIMIT,
        "start_limit_seconds": START_LIMIT,
        "caller_gone_seconds": CALLER_GONE,
        "overload_hold_seconds": HOLD,
        "terms": terms(),
    }
    values.update(changed)
    return _event(
        "ModelDecided",
        "decided",
        when,
        decision=what if what is not None else decision(question),
        **values,
    )


def start_answered(question: Any, start: str, when: datetime = NOON) -> Any:
    return _event(
        "ModelStartAnswered",
        "start_answered",
        when,
        ask_id=question.ask_id,
        start=R.EnumOverflowStart(start),
    )


def runs_seen(*runs: Any, when: datetime = NOON) -> Any:
    return _event(
        "ModelRunsSeen", "runs_seen", when, runs=runs, micro_usd_per_minute=PRICE
    )


def report_read(
    question: Any,
    names: tuple[str, ...],
    complete: bool = True,
    run_id: int = 7,
    when: datetime = NOON,
) -> Any:
    return _event(
        "ModelReportRead",
        "report_read",
        when,
        ask_id=question.ask_id,
        run_id=run_id,
        names=names,
        is_complete=complete,
    )


def time_passed(when: datetime = NOON, **changed: Any) -> Any:
    values: dict[str, Any] = {
        "start_limit_seconds": START_LIMIT,
        "finish_limit_seconds": FINISH_LIMIT,
        "caller_gone_seconds": CALLER_GONE,
        "outside_lifetime_minutes": LIFETIME_MINUTES,
        "keep_minutes": KEEP_MINUTES,
    }
    values.update(changed)
    return _event("ModelTimePassed", "time_passed", when, **values)


def offer(event: Any, held: Any = None, today: Any = None) -> Any:
    today = today if today is not None else day()
    return R.ModelOverflowOffer(
        event=event,
        day=today.day,
        places_left=event.day_limit - today.runs,
        load=held if held is not None else busy_load(),
    )


def only(records: Any, question: Any) -> Any:
    matches = [item for item in records if item.ask.ask_id == question.ask_id]
    assert len(matches) == 1, f"expected one record of the question, got {len(matches)}"
    return matches[0]


def now_is(item: Any, phase: str, reason: str | None = None) -> None:
    assert item.phase == R.EnumOverflowPhase(phase), (item.phase, item.reason)
    if reason is not None:
        assert item.reason == R.EnumOverflowReason(reason), (item.phase, item.reason)
