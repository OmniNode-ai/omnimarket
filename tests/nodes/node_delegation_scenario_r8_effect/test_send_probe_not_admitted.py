# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The R8 send step waits out a probe_not_admitted refusal and retries once (OMN-27708).

The recorded terminal: the delegate command ended failed with
``probe_not_admitted: reason=check_ran_within_minimum_interval``, because the
scenario sent its synthetic run inside the probe minimum interval of its own
previous run. The send step waits the declared interval and retries once; a
second refusal, or any other failure, still raises the typed reason.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers import (
    adapter_r8_lane,
    handler_scenario_r8,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.adapter_r8_lane import (
    LaneReadError,
    ModelSendRequest,
    ProtocolR8Lane,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.handler_scenario_r8 import (
    load_lane_settings,
)
from tests.nodes.node_delegation_scenario_r8_effect.test_send_delegate_failed_terminal import (
    KAFKA_OVERLAY,
)

pytestmark = pytest.mark.unit

SETTINGS = load_lane_settings()
NOT_ADMITTED = (
    "probe_not_admitted: reason=check_ran_within_minimum_interval; a probe request "
    "runs once per check per minimum interval and never ahead of lane work, so no "
    "rung was run"
)
PROBE_CONTRACT = (
    Path(adapter_r8_lane.__file__).resolve().parents[2]
    / "node_delegate_skill_orchestrator"
    / "contract.yaml"
)


def _failed(reason: str) -> str:
    return json.dumps(
        {
            SETTINGS.delegate_id_key: "run-1",
            SETTINGS.delegate_status_key: SETTINGS.delegate_failed_status,
            "result": {"terminal_payload": {"payload": {"error_message": reason}}},
        }
    )


def _success() -> str:
    return json.dumps({SETTINGS.delegate_id_key: "run-2", "status": "success"})


def _lane(
    monkeypatch: pytest.MonkeyPatch, outputs: list[str]
) -> tuple[ProtocolR8Lane, list[float], list[object]]:
    """The real bus lane; each delegate call prints the next of ``outputs``; sleeps are recorded."""
    assert SETTINGS.bus is not None
    runs: list[object] = []
    sleeps: list[float] = []

    def fake_run(argv: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess:
        runs.append(argv)
        return subprocess.CompletedProcess(
            list(argv), 0, stdout=outputs[len(runs) - 1], stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(adapter_r8_lane.time, "sleep", sleeps.append)
    lane = handler_scenario_r8._build_bus_lane(
        SETTINGS, {SETTINGS.bus.workspace_env: "/workspace"}, KAFKA_OVERLAY
    )
    return lane, sleeps, runs


def _request() -> ModelSendRequest:
    return ModelSendRequest(
        task_type="summarization",
        prompt="p",
        traffic_class="synthetic",
        source_surface="readiness_probe",
    )


def test_golden_not_admitted_waits_the_declared_interval_and_retries_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane, sleeps, runs = _lane(monkeypatch, [_failed(NOT_ADMITTED), _success()])
    assert lane.send(_request()) == "run-2"
    assert sleeps == [SETTINGS.probe_retry_wait_seconds]
    assert len(runs) == 2


def test_error_chain_not_admitted_twice_fails_with_the_typed_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane, sleeps, runs = _lane(
        monkeypatch, [_failed(NOT_ADMITTED), _failed(NOT_ADMITTED)]
    )
    with pytest.raises(LaneReadError) as raised:
        lane.send(_request())
    assert "probe_not_admitted" in str(raised.value)
    assert "check_ran_within_minimum_interval" in str(raised.value)
    assert len(sleeps) == 1
    assert len(runs) == 2


def test_error_chain_another_failure_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane, sleeps, runs = _lane(monkeypatch, [_failed("no provider key")])
    with pytest.raises(LaneReadError):
        lane.send(_request())
    assert sleeps == []
    assert len(runs) == 1


def test_not_admitted_wait_covers_the_declared_probe_minimum_interval() -> None:
    """The wait is at least the interval the admission rule declares at its source."""
    declared = yaml.safe_load(PROBE_CONTRACT.read_text(encoding="utf-8"))[
        "probe_admission"
    ]["min_interval_seconds"]
    assert SETTINGS.probe_retry_wait_seconds >= declared


# -- an organic flight is a retry, not a reading (OMN-27757) ---------------------------------------------------------------

IN_FLIGHT = (
    "probe_not_admitted: reason=organic_work_in_flight; a probe request "
    "runs once per check per minimum interval and never ahead of lane work, so no "
    "rung was run"
)
UNITS_CONTRACT = (
    Path(adapter_r8_lane.__file__).resolve().parents[2]
    / "node_host_installer_registry_units"
    / "contract.yaml"
)
READINESS_WAIT_SECONDS = (
    850  # the unit's wait for the dev host's /ready, before the scenario starts
)


def test_golden_organic_flight_is_sent_again_until_the_flight_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane, sleeps, runs = _lane(
        monkeypatch,
        [_failed(IN_FLIGHT), _failed(IN_FLIGHT), _failed(IN_FLIGHT), _success()],
    )
    assert lane.send(_request()) == "run-2"
    assert sleeps == [SETTINGS.probe_organic_flight_poll_seconds] * 3
    assert len(runs) == 4


def test_error_chain_a_flight_that_outlasts_the_budget_is_named_after_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    polls = int(
        SETTINGS.probe_organic_flight_wait_seconds
        // SETTINGS.probe_organic_flight_poll_seconds
    )
    lane, sleeps, runs = _lane(monkeypatch, [_failed(IN_FLIGHT)] * (polls + 2))
    with pytest.raises(LaneReadError) as raised:
        lane.send(_request())
    assert "organic_work_in_flight" in str(raised.value)
    assert sum(sleeps) == SETTINGS.probe_organic_flight_wait_seconds
    assert len(runs) == polls + 1


def test_the_flight_wait_does_not_spend_the_minimum_interval_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane, sleeps, runs = _lane(
        monkeypatch, [_failed(IN_FLIGHT), _failed(NOT_ADMITTED), _success()]
    )
    assert lane.send(_request()) == "run-2"
    assert sleeps == [
        SETTINGS.probe_organic_flight_poll_seconds,
        SETTINGS.probe_retry_wait_seconds,
    ]
    assert len(runs) == 3


def test_the_waits_fit_inside_the_unit_run_timeout() -> None:
    """The unit kills a run at run_timeout_s: the readiness wait, both send waits and the run's own two waits must fit."""
    run_timeout = yaml.safe_load(UNITS_CONTRACT.read_text(encoding="utf-8"))["units"][
        "scenario-r8-systemd"
    ]["schedule"]["run_timeout_s"]
    inputs = yaml.safe_load(
        (
            Path(adapter_r8_lane.__file__).resolve().parents[1]
            / "inputs"
            / "r8_run.yaml"
        ).read_text(encoding="utf-8")
    )
    worst = (
        READINESS_WAIT_SECONDS
        + SETTINGS.probe_organic_flight_wait_seconds
        + SETTINGS.probe_retry_wait_seconds
        + 2 * inputs["wait_timeout_seconds"]
    )
    assert worst <= run_timeout
