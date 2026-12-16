# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick's verdict per declared reader (OMN-20689).

A child that exits 0 is not thereby a completed fire: each case below is a class of fire the
old exit-code rule receipted ``completed`` and the reader table now refuses or degrades.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.morning_tick.model_tick_verdict import (
    ModelTickEvidence,
    ModelTickVerdictRequest,
    ModelTickVerdictResult,
    ModelVerdictPolicy,
    ModelVerdictReader,
)
from omnimarket.nodes.node_morning_tick_verdict_compute.handlers.handler_morning_tick_verdict import (
    HandlerMorningTickVerdict,
)

pytestmark = pytest.mark.unit

NODE = "node_morning_ground_state_orchestrator"
POLICY = ModelVerdictPolicy(
    readers={
        "dod-closeout-sweep": ModelVerdictReader(kind="workflow-result-file"),
        "morning-ground-state": ModelVerdictReader(
            kind="node-json-receipt", node_name=NODE
        ),
        "linear-snapshot": ModelVerdictReader(
            kind="status-line",
            line_prefix="linear-snapshot",
            ok_statuses=("written",),
            degraded_statuses=("partial", "stale"),
        ),
        "hourly-tick": ModelVerdictReader(kind="tick-result-json"),
        "adopt-merged": ModelVerdictReader(kind="adoption-log"),
        "worktree-reconcile": ModelVerdictReader(
            kind="exit-code", reason="the runner exits non-zero on failure"
        ),
    },
    log_failure_prefixes=("BUNDLE_FAILED",),
)
RECEIPT: dict[str, object] = {
    "node_name": NODE,
    "status": "success",
    "exit_code": 0,
    "result": {"date": "2026-12-15", "goal": {}},
}


def judge(
    workflow: str,
    phase: str = "completed",
    exit_code: int = 0,
    selftest: bool = False,
    **evidence: Any,
) -> ModelTickVerdictResult:
    return HandlerMorningTickVerdict().handle(
        ModelTickVerdictRequest(
            workflow=workflow,
            phase=phase,
            exit=exit_code,
            selftest=selftest,
            policy=POLICY,
            evidence=ModelTickEvidence(run_date="2026-12-15", **evidence),
        )
    )


def test_selftest_is_returned_unjudged() -> None:
    result = judge("dod-closeout-sweep", selftest=True, result_file_state="absent")
    assert (result.phase, result.exit) == ("completed", 0)


def test_workflow_absent_from_the_table_is_refused_78() -> None:
    result = judge("surprise-job")
    assert result.refused
    assert result.exit == 78
    assert result.notice_line


def test_exit_code_reader_keeps_a_clean_exit() -> None:
    result = judge("worktree-reconcile")
    assert (result.phase, result.exit) == ("completed", 0)


@pytest.mark.parametrize(
    ("state", "channel"), [("absent", "absent"), ("unreadable", "invalid")]
)
def test_result_file_absent_or_unreadable_is_result_invalid(
    state: str, channel: str
) -> None:
    result = judge("dod-closeout-sweep", result_file_state=state)
    assert (result.phase, result.exit) == ("result_invalid", 65)
    assert result.result_channel == channel
    assert result.notice_line


def test_result_file_failed_header_is_failed_70() -> None:
    result = judge(
        "dod-closeout-sweep", result_file_state="read", result_file_failed_header=True
    )
    assert (result.phase, result.exit) == ("failed", 70)
    assert result.degraded_class == "workflow-failed"
    assert result.notice_line


def test_result_file_clean_is_completed() -> None:
    result = judge("dod-closeout-sweep", result_file_state="read")
    assert (result.phase, result.exit) == ("completed", 0)


def test_truncated_marker_is_degraded() -> None:
    result = judge(
        "dod-closeout-sweep", result_file_state="read", truncated_marker_seen=True
    )
    assert (result.phase, result.exit) == ("degraded", 70)
    assert result.degraded_class == "workflow-result-truncated"
    assert result.result_truncated


def test_node_receipt_success_is_completed() -> None:
    result = judge("morning-ground-state", receipt=RECEIPT)
    assert (result.phase, result.exit, result.result_channel) == (
        "completed",
        0,
        "read",
    )


@pytest.mark.parametrize(
    ("receipt", "slug"),
    [
        (None, "no-receipt"),
        ({**RECEIPT, "status": "stale"}, "receipt-not-success"),
        (
            {**RECEIPT, "result": {"date": "2026-12-14", "goal": {}}},
            "receipt-wrong-date",
        ),
        ({**RECEIPT, "result": {"date": "2026-12-15"}}, "receipt-no-goal"),
    ],
)
def test_node_receipt_unsound_is_result_invalid(
    receipt: dict[str, object] | None, slug: str
) -> None:
    result = judge("morning-ground-state", receipt=receipt)
    assert (result.phase, result.exit) == ("result_invalid", 65)
    assert result.degraded_class == slug
    assert result.notice_line


def test_failed_node_without_receipt_stays_failed() -> None:
    result = judge("morning-ground-state", phase="failed", exit_code=3)
    assert (result.phase, result.exit, result.result_channel) == ("failed", 3, "absent")


def test_status_line_missing_is_result_invalid() -> None:
    result = judge("linear-snapshot", status_line=None)
    assert (result.phase, result.exit) == ("result_invalid", 65)
    assert result.degraded_class == "no-status-line"


def test_status_line_written_is_completed() -> None:
    result = judge(
        "linear-snapshot", status_line="linear-snapshot | written path=/x issues=3"
    )
    assert (result.phase, result.exit) == ("completed", 0)


def test_stale_snapshot_serve_is_degraded() -> None:
    result = judge(
        "linear-snapshot",
        status_line="linear-snapshot | stale path=/x issues=3 reason: Linear answered 429; "
        "serving the snapshot read 3601s ago",
    )
    assert (result.phase, result.exit, result.degraded_class) == (
        "degraded",
        70,
        "stale",
    )
    assert "stale" in result.notice_line


def test_failed_status_line_is_failed() -> None:
    result = judge("linear-snapshot", status_line="linear-snapshot | failed reason: x")
    assert (result.phase, result.exit) == ("failed", 70)


def test_unknown_status_word_is_result_invalid() -> None:
    result = judge("linear-snapshot", status_line="linear-snapshot | wat path=/x")
    assert (result.phase, result.exit) == ("result_invalid", 65)


@pytest.mark.parametrize("state", ["absent", "unreadable"])
def test_tick_result_not_read_is_result_invalid(state: str) -> None:
    result = judge("hourly-tick", tick_result_state=state)
    assert (result.phase, result.exit) == ("result_invalid", 65)
    assert result.notice_line


def test_tick_result_degraded_bus() -> None:
    result = judge(
        "hourly-tick",
        tick_result_state="read",
        tick_result_phase="degraded",
        tick_result_class="bus",
    )
    assert (result.phase, result.exit, result.degraded_class) == ("degraded", 70, "bus")


def test_tick_result_completed() -> None:
    result = judge(
        "hourly-tick", tick_result_state="read", tick_result_phase="completed"
    )
    assert (result.phase, result.exit) == ("completed", 0)


@pytest.mark.parametrize(
    ("lines", "phase", "exit_code", "cls"),
    [
        ((), "result_invalid", 65, "no-result-line"),
        (("ADOPTION: prs=2 errors=0",), "completed", 0, ""),
        (("ADOPTION: prs=2 errors=1", "ADOPTION-ERROR x"), "completed", 0, ""),
        (
            ("ADOPTION: prs=2 errors=0", "ADOPTION-ERROR x"),
            "result_invalid",
            65,
            "errors-uncounted",
        ),
        (
            ("ADOPTION: prs=2 errors=0", "ADOPTION-RED held"),
            "degraded",
            70,
            "plugin-update-refused",
        ),
    ],
)
def test_adoption_log(
    lines: tuple[str, ...], phase: str, exit_code: int, cls: str
) -> None:
    result = judge("adopt-merged", adoption_lines=lines)
    assert (result.phase, result.exit, result.degraded_class) == (phase, exit_code, cls)


def test_log_failure_marker_over_exit_zero_is_failed() -> None:
    result = judge("worktree-reconcile", log_failure_line="BUNDLE_FAILED x")
    assert (result.phase, result.exit, result.degraded_class) == (
        "failed",
        70,
        "log-shows-failure",
    )


@pytest.mark.parametrize(
    "workflow", ["dod-closeout-sweep", "linear-snapshot", "hourly-tick"]
)
def test_a_fire_that_is_not_completed_always_says_why(workflow: str) -> None:
    result = judge(workflow)
    assert result.phase != "completed"
    assert result.notice_line


def test_contract_terminal_event_is_the_completed_topic() -> None:
    from pathlib import Path

    import yaml

    contract_path = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_morning_tick_verdict_compute/contract.yaml"
    )
    contract = yaml.safe_load(contract_path.read_text("utf-8"))
    assert (
        contract["terminal_event"]
        == "onex.evt.omnimarket.morning-tick-verdict-completed.v1"
    )
