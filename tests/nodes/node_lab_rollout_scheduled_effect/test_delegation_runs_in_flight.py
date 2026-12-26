# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The count of delegation runs in flight never takes a climb for an end (OMN-28296).

The lines are recorded from a runtime's log of 2026-12-26, cut to the fields the count reads. The first run climbed
three times and stopped without an end line; the work record holds its terminal at 01:24:32.
"""

from __future__ import annotations

import io
import json

import pytest

from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_delegation_runs_in_flight as module,
)

pytestmark = pytest.mark.unit

CLIMBED = "ea326ea3-3756-46dc-993c-a95e540cc0e9"
ACCEPTED = "11ef3033-9867-42b4-b3b4-22cfbc446bc0"
_KERNEL = "[INFO] omnibase_infra.runtime.service_kernel: Command dispatched: node="
_DECIDED = (
    "[INFO] omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow:"
    " delegation acceptance decision: decision="
)
RECORDED = [
    f"2026-12-26 01:21:53 {_KERNEL}node_delegate_skill_orchestrator correlation_id={ACCEPTED} package=omnimarket",
    f"2026-12-26 01:22:57 {_KERNEL}node_delegate_skill_orchestrator correlation_id={CLIMBED} package=omnimarket",
    f"2026-12-26 01:23:11 {_DECIDED}climb reason=acceptance_criteria_failed tier=local correlation_id={CLIMBED}",
    f"2026-12-26 01:23:12 {_KERNEL}node_delegation_routing_reducer correlation_id={CLIMBED} package=omnimarket",
    f"2026-12-26 01:23:24 {_DECIDED}climb reason=acceptance_criteria_failed tier=local correlation_id={CLIMBED}",
    f"2026-12-26 01:23:32 {_KERNEL}node_llm_delegation_call_effect correlation_id={CLIMBED} package=omnimarket",
    f"2026-12-26 01:23:52 {_DECIDED}accept reason=quality_bar_met tier=local correlation_id={ACCEPTED}",
    f"2026-12-26 01:24:27 {_DECIDED}climb reason=acceptance_criteria_failed tier=local correlation_id={CLIMBED}",
]


def _open(lines: list[str], *ended: str) -> list[str]:
    return [run["run_id"] for run in module.runs_in_flight(lines, ended)]


def test_a_run_that_climbs_is_still_in_flight() -> None:
    assert _open(RECORDED[:3]) == [ACCEPTED, CLIMBED]
    assert _open(RECORDED[:6]) == [ACCEPTED, CLIMBED]


def test_an_accepted_run_has_ended() -> None:
    assert _open(RECORDED[:7]) == [CLIMBED]


def test_a_run_without_an_end_line_leaves_only_by_name() -> None:
    assert _open(RECORDED) == [CLIMBED]
    assert _open(RECORDED, CLIMBED) == []


@pytest.mark.parametrize(
    "end",
    [
        f"{_DECIDED}terminate reason=acceptance_criteria_failed correlation_id={CLIMBED}",
        f"[ERROR] handler_wiring: metric_name=boundary_failure_terminalized correlation_id={CLIMBED}",
    ],
)
def test_a_terminated_or_failed_run_has_ended(end: str) -> None:
    assert _open([*RECORDED, f"2026-12-26 01:24:30 {end}"]) == []


def test_the_command_prints_what_is_open(capsys: pytest.CaptureFixture[str]) -> None:
    assert module.main([], log=io.StringIO("\n".join(RECORDED))) == 0
    assert json.loads(capsys.readouterr().out) == [
        {
            "run_id": CLIMBED,
            "opened": "2026-12-26 01:22:57",
            "last_decision": "climb",
        }
    ]
    assert module.main(["--ended", CLIMBED], log=io.StringIO("\n".join(RECORDED))) == 0
    assert json.loads(capsys.readouterr().out) == []
