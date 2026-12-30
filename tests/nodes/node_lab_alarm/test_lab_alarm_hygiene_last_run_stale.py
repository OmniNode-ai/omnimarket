# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the hygiene_last_run_stale condition handler and its host source.

Golden: a host whose hygiene evidence is older than the bound alarms under ``host:<name>`` and a fresh one does not.
Replay of 2026-12-16: two hosts whose last run is 2.5 days old both alarm. Error: an unreachable host or output that is
not a clock reading is INDETERMINATE, never OK and never ALARM. Seam: persist_runs=2 waits on run 1 and alarms on run 2.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence

import pytest

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryGrowthStreaks,
    InMemoryHygieneLastRunSource,
)
from omnimarket.nodes.node_lab_alarm.adapters.runtime_adapters import (
    SshHygieneLastRunSource,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_hygiene_last_run_stale import (
    HandlerHygieneLastRunStale,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_hygiene_last_run_stale import (
    EnumHygieneLastRunStaleOutcome,
    ModelHygieneLastRunStaleCommand,
    ModelHygieneLastRunStaleResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelConditionPersistence,
    ModelHygieneHost,
    ModelHygieneLastRunStaleSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import HygieneSourceUnreadableError

pytestmark = pytest.mark.unit

_NOW = 1_800_000_000
_BOUND = 28800.0
_HOSTS = (
    ModelHygieneHost(name="host-a", host_command=("ssh", "host-a")),
    ModelHygieneHost(name="host-b", host_command=("ssh", "host-b")),
)


def _settings(persist_runs: int = 1) -> ModelHygieneLastRunStaleSettings:
    return ModelHygieneLastRunStaleSettings(
        hosts=_HOSTS,
        evidence_file=".local/state/example/last-run.json",
        max_age_seconds=_BOUND,
        timeout_seconds=10,
        persistence=ModelConditionPersistence(
            persist_runs=persist_runs, streak_path=".onex_state/example.json"
        ),
    )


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
            state_kept=False,
        )


def _handler(
    source: InMemoryHygieneLastRunSource,
    persist_runs: int = 1,
    delivery: _Delivery | None = None,
) -> HandlerHygieneLastRunStale:
    return HandlerHygieneLastRunStale(
        settings=_settings(persist_runs),
        source=source,
        streaks=InMemoryGrowthStreaks(),
        delivery=delivery,
    )


def _run(handler: HandlerHygieneLastRunStale) -> ModelHygieneLastRunStaleResult:
    return handler.handle(ModelHygieneLastRunStaleCommand(correlation_id="t"))


def _two(a_age: int, b_age: int) -> InMemoryHygieneLastRunSource:
    return InMemoryHygieneLastRunSource(
        {
            "host-a": (False, _NOW - a_age, _NOW),
            "host-b": (False, _NOW - b_age, _NOW),
        }
    )


def test_fresh_evidence_is_ok() -> None:
    result = _run(_handler(_two(3600, 60)))
    assert result.outcome is EnumHygieneLastRunStaleOutcome.OK
    assert result.alarms == ()


def test_stale_evidence_alarms_only_the_stale_host() -> None:
    result = _run(_handler(_two(30000, 60)))
    assert result.outcome is EnumHygieneLastRunStaleOutcome.ALARM
    assert len(result.alarms) == 1
    assert result.alarms[0].startswith("host:host-a: ")


def test_replay_2026_12_16_two_hosts_idle_two_and_a_half_days_both_alarm() -> None:
    result = _run(_handler(_two(216000, 216000)))
    assert result.outcome is EnumHygieneLastRunStaleOutcome.ALARM
    assert len(result.alarms) == 2


def test_the_bound_itself_does_not_alarm_and_one_second_past_it_does() -> None:
    result = _run(_handler(_two(28800, 28801)))
    assert len(result.alarms) == 1
    assert result.alarms[0].startswith("host:host-b: ")


def test_missing_evidence_file_alarms_as_no_last_run() -> None:
    src = InMemoryHygieneLastRunSource(
        {"host-a": (True, 0, _NOW), "host-b": (False, _NOW - 60, _NOW)}
    )
    result = _run(_handler(src))
    assert result.outcome is EnumHygieneLastRunStaleOutcome.ALARM
    assert "no-last-run" in result.alarms[0]


def test_unreachable_host_is_indeterminate_not_ok() -> None:
    src = InMemoryHygieneLastRunSource(
        {"host-b": (False, _NOW - 60, _NOW)}, unreachable={"host-a": "ssh timed out"}
    )
    result = _run(_handler(src))
    assert result.outcome is EnumHygieneLastRunStaleOutcome.INDETERMINATE
    assert result.alarms == ()


def test_streak_waits_then_alarms_on_the_second_run() -> None:
    handler = _handler(_two(30000, 60), persist_runs=2)
    first = _run(handler)
    assert first.outcome is EnumHygieneLastRunStaleOutcome.OK
    assert first.reasons == ("waiting:host:host-a: run 1 of 2",)
    assert _run(handler).outcome is EnumHygieneLastRunStaleOutcome.ALARM


def test_probe_keeps_no_streak() -> None:
    handler = _handler(_two(30000, 60), persist_runs=2)
    probe = ModelHygieneLastRunStaleCommand(correlation_id="p", write=False)
    handler.handle(probe)
    handler.handle(probe)
    assert _run(handler).outcome is EnumHygieneLastRunStaleOutcome.OK


def test_an_alarm_is_handed_to_delivery_with_its_host_subject() -> None:
    delivery = _Delivery()
    result = _run(_handler(_two(30000, 60), delivery=delivery))
    assert "delivery-unavailable" not in result.failure
    assert [a.subject for a in delivery.requests[0].alarms] == ["host:host-a"]


def test_overlay_refuses_a_missing_bound() -> None:
    with pytest.raises(ValueError, match="max_age_seconds"):
        ModelHygieneLastRunStaleSettings.model_validate(
            {
                "hosts": [{"name": "h", "host_command": ["ssh", "h"]}],
                "evidence_file": "x",
                "timeout_seconds": 5,
                "persistence": {"persist_runs": 1, "streak_path": "s"},
            }
        )


class _Run:
    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.stdout, self.stderr, self.returncode = stdout, "", returncode


def _ssh(monkeypatch: pytest.MonkeyPatch, outcome: object) -> list[list[str]]:
    seen: list[list[str]] = []

    def fake(argv: Sequence[str], **_: object) -> _Run:
        seen.append(list(argv))
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, _Run)
        return outcome

    monkeypatch.setattr(subprocess, "run", fake)
    return seen


def _source() -> SshHygieneLastRunSource:
    return SshHygieneLastRunSource(_HOSTS, "/p/last-run.json", 5)


def test_ssh_source_reads_mtime_and_host_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _ssh(monkeypatch, _Run("1799990000\n1800000000\n"))
    assert _source().read("host-a") == (False, 1799990000, 1800000000)
    assert seen[0][:2] == ["ssh", "host-a"]
    assert "/p/last-run.json" in seen[0][-1]


def test_ssh_source_reports_a_missing_file(monkeypatch: pytest.MonkeyPatch) -> None:
    _ssh(monkeypatch, _Run("missing\n1800000000\n"))
    assert _source().read("host-a") == (True, 0, 1800000000)


@pytest.mark.parametrize(
    "outcome",
    [
        _Run("garbage\n"),
        _Run("12\n"),
        _Run("", returncode=255),
        subprocess.TimeoutExpired("ssh", 5),
        OSError("no ssh"),
    ],
)
def test_ssh_source_failures_are_unreadable(
    monkeypatch: pytest.MonkeyPatch, outcome: object
) -> None:
    _ssh(monkeypatch, outcome)
    with pytest.raises(HygieneSourceUnreadableError):
        _source().read("host-a")
