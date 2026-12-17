# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A quality veto reason longer than the old cut reaches the r8 job record whole."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers import delegation_readiness_scenario
from omnimarket.models.model_delegation_scenario import ModelScenarioResult
from omnimarket.nodes.node_delegation_scenario_r8_effect import runtime_scenario_r8_tick
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.handler_scenario_r8 import (
    HandlerScenarioR8,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome

VETO_REASON = (
    "pre_filter_rejected: actual_score=1.000 required_bar=0.800 "
    "score_vs_bar=at_or_above_bar authority_source=task_class:summarization "
    "score_source=quality_gate_graded_score; "
    "deciding_rules=min_length,no_placeholder,structure_headings; "
    "failures=WEAK_OUTPUT: response length 42 below minimum 100"
)
DETAIL = f"send: the delegate command (exit 1) ended failed: {VETO_REASON}"


@pytest.mark.unit
def test_veto_reason_past_the_old_cut_is_kept_in_the_job_record_and_the_row(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    assert len(DETAIL) > 240
    rows: list[str] = []

    def append(self, row: str, request_id: str) -> ModelAppendOutcome:
        rows.append(row)
        return ModelAppendOutcome(status="accepted")

    monkeypatch.setattr(CommandLedgerAppender, "append", append)
    monkeypatch.setattr(
        HandlerScenarioR8,
        "_scenario",
        lambda _self, assertions: assertions.append("-send") or DETAIL,
    )
    monkeypatch.setattr(
        delegation_readiness_scenario,
        "wait_for_dev_readiness",
        lambda *_args, **_kwargs: True,
        raising=False,
    )
    monkeypatch.setattr(runtime_scenario_r8_tick, "r8_settings_store", lambda: None)
    monkeypatch.setenv("ONEX_LEDGER_BUS_APPEND_COMMAND", "test-append")
    monkeypatch.delenv("ONEX_BUS_EMIT_COMMAND", raising=False)
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    state = tmp_path / "state"

    runtime_scenario_r8_tick.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(state)]
    )

    result = ModelScenarioResult.model_validate_json(capsys.readouterr().out)
    assert result.detail == DETAIL
    assert "deciding_rules=" in result.detail
    assert "failures=" in result.detail
    assert len(rows) == 1
    assert rows[0].endswith(f"| {DETAIL}")
