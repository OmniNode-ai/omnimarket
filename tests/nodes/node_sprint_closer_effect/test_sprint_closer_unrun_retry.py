# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket whose checks did not run only because a product clone was behind its remote, or because the ticket read
did not answer in time, is read again after the wait the node contract declares, up to the tries it declares."""

from __future__ import annotations

import threading
import time
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import yaml

from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_sources
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LinearIssue,
    LiveSprintCloserSources,
    live_sources_from_env,
    map_dod_checks,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCloserVerdict,
    ModelCheckResult,
    ModelSprintCloserPlan,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import AllowingCloseout

pytestmark = pytest.mark.unit

_WAIT = "ONEX_SPRINT_CLOSER_UNRUN_RETRY_WAIT_S"
_TRIES = "ONEX_SPRINT_CLOSER_UNRUN_MAX_TRIES"
PLAN = ModelSprintCloserPlan(
    project_id="p", owner_assignees=("Owner",), actor="closer", dry_run=False
)
Read = tuple[str | None, str | None, tuple[ModelCheckResult, ...]]


def _declared(name: str) -> int:
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return int(yaml.safe_load(text)["env_dependencies"][name]["default"])


def _check(
    status: str,
    cause: str | None = None,
    message: str = "",
    evidence_id: str = "e1",
) -> dict[str, object]:
    return {
        "evidence_id": evidence_id,
        "status": status,
        "unverifiable_cause": cause,
        "message": message,
        "binds_ac": ["AC1"],
        "proof_class": "behavior",
        "test_commands": ["uv run pytest tests/test_one.py -q"],
    }


PASS = _check("verified")
BEHIND = _check(
    "skipped",
    "product_clone_stale",
    "PRODUCT_CLONE_NOT_FRESH: the check's cwd names a clone behind 1",
)
READ_TIMEOUT = _check(
    "skipped",
    "gate_phase_bound_exceeded",
    "GATE_PHASE_BOUND_EXCEEDED: phase=ticket_read elapsed=60.0s bound=60s.",
)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    # The closer's module only: patching ``time`` itself also records the sleeps
    # of any other live thread in the test worker.
    stand_in = SimpleNamespace(monotonic=fake.monotonic, sleep=fake.sleep)
    monkeypatch.setattr(sprint_closer_sources, "time", stand_in)
    return fake


class _Linear:
    def __init__(self) -> None:
        self.done: list[str] = []

    def read_issue(self, ticket_id: str) -> LinearIssue:
        return LinearIssue(
            identifier=ticket_id,
            title=ticket_id,
            description="- [ ] AC1: one -- falsifier: uv run pytest tests/test_one.py\n",
            state="Done" if ticket_id in self.done else "In Review",
            assignee="Owner",
        )

    def comment(self, ticket_id: str, body: str) -> None:
        return None

    def set_done(self, ticket_id: str) -> None:
        self.done.append(ticket_id)


class _Dod:
    """Answers each read with the next list of check rows; the last list repeats."""

    def __init__(
        self, clock: _Clock, *reads: list[dict[str, object]], seconds: float = 40.0
    ) -> None:
        self.clock = clock
        self.reads = list(reads)
        self.seconds = seconds
        self.calls = 0

    def run(self, ticket_id: str, deadline: float | None = None) -> Read:
        rows = self.reads[min(self.calls, len(self.reads) - 1)]
        self.calls += 1
        self.clock.now += self.seconds
        if not rows:
            return None, "dod_verify timed out", ()
        return map_dod_checks({"checks": rows, "contract_repository": "r"})


def _sources(dod: _Dod) -> tuple[LiveSprintCloserSources, _Linear]:
    linear = _Linear()
    return (
        LiveSprintCloserSources(
            linear=cast(Any, linear),
            dod=cast(Any, dod),
            closeout=AllowingCloseout(),
        ),
        linear,
    )


@pytest.mark.parametrize("unrun", [BEHIND, READ_TIMEOUT])
def test_an_unrun_check_of_a_passing_ticket_is_read_again_and_closes(
    clock: _Clock, unrun: dict[str, object]
) -> None:
    dod = _Dod(clock, [unrun], [PASS])
    sources, linear = _sources(dod)

    outcome = sources.run_ticket(PLAN, "OMN-1")

    assert outcome.verdict is EnumCloserVerdict.CLOSE
    assert linear.done == ["OMN-1"]
    assert dod.calls == 2
    assert clock.sleeps == [_declared(_WAIT)]


def test_a_ticket_that_still_cannot_run_is_left_naming_the_reason(
    clock: _Clock,
) -> None:
    dod = _Dod(clock, [BEHIND])
    sources, linear = _sources(dod)

    outcome = sources.run_ticket(PLAN, "OMN-1")

    assert dod.calls == _declared(_TRIES)
    assert clock.sleeps == [_declared(_WAIT)] * (_declared(_TRIES) - 1)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert linear.done == []
    assert any("PRODUCT_CLONE_NOT_FRESH" in m for m in outcome.missing)


class _DodBesideASleepingThread(_Dod):
    """Another thread of the same process sleeps while the closer reads."""

    def run(self, ticket_id: str, deadline: float | None = None) -> Read:
        other = threading.Thread(target=lambda: time.sleep(0.4))
        other.start()
        other.join()
        return super().run(ticket_id, deadline)


def test_another_threads_sleep_is_not_read_as_the_closers_wait(
    clock: _Clock,
) -> None:
    dod = _DodBesideASleepingThread(clock, [BEHIND])
    sources, _ = _sources(dod)

    sources.run_ticket(PLAN, "OMN-1")

    assert clock.sleeps == [_declared(_WAIT)] * (_declared(_TRIES) - 1)


def test_a_later_read_with_no_checks_keeps_the_reason_of_the_earlier_one(
    clock: _Clock,
) -> None:
    dod = _Dod(clock, [BEHIND], [])
    sources, _ = _sources(dod)

    outcome = sources.run_ticket(PLAN, "OMN-1")

    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert any("PRODUCT_CLONE_NOT_FRESH" in m for m in outcome.missing)


@pytest.mark.parametrize(
    "other",
    [
        _check("failed", evidence_id="e2", message="assertion"),
        _check("skipped", "check_budget_exceeded", evidence_id="e2"),
        _check("skipped", "product_clone_freshness_unknown", evidence_id="e2"),
        _check(
            "skipped",
            "gate_phase_bound_exceeded",
            "GATE_PHASE_BOUND_EXCEEDED: phase=item:x elapsed=300.0s bound=300s.",
            evidence_id="e2",
        ),
        _check("skipped", evidence_id="e2"),
    ],
    ids=["failed", "other-cause", "freshness-unknown", "item-bound", "plain-skip"],
)
def test_any_other_failed_or_unrun_check_means_no_second_read(
    clock: _Clock, other: dict[str, object]
) -> None:
    dod = _Dod(clock, [BEHIND, other], [PASS])
    sources, linear = _sources(dod)

    outcome = sources.run_ticket(PLAN, "OMN-1")

    assert dod.calls == 1
    assert clock.sleeps == []
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert linear.done == []


def test_waits_and_tries_fit_inside_the_activity_limit(clock: _Clock) -> None:
    start = clock.now
    dod = _Dod(clock, [BEHIND], seconds=400.0)
    sources, _ = _sources(dod)

    outcome = sources.run_ticket(PLAN, "OMN-1")

    assert dod.calls == 2
    assert clock.now - start <= PLAN.activity_timeout_seconds
    assert outcome.verdict is EnumCloserVerdict.LEAVE


def test_wait_and_tries_are_contract_defaults_with_an_environment_override(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sprint_closer_sources, "load_scope_overlay", lambda: None)
    monkeypatch.delenv(_WAIT, raising=False)
    monkeypatch.delenv(_TRIES, raising=False)
    declared = live_sources_from_env(tmp_path)
    assert declared.unrun_retry_wait_seconds == _declared(_WAIT)
    assert declared.unrun_max_tries == _declared(_TRIES)

    monkeypatch.setenv(_WAIT, "7")
    monkeypatch.setenv(_TRIES, "5")
    overridden = live_sources_from_env(tmp_path)
    assert overridden.unrun_retry_wait_seconds == 7
    assert overridden.unrun_max_tries == 5


def test_the_declared_wait_covers_the_measured_clone_lag() -> None:
    """The longest of 183 omnimarket merges took 185 s to reach the clone."""
    assert _declared(_WAIT) > 185
