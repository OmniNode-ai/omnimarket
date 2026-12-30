# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21262 AC2: every promise in the setup notice holds in the tree that ships it.

``onex setup`` prints LADDER_NOTICE before the first model question. It makes
three promises about a task none of the chosen models can finish: it goes back
to Claude Code, it shows no savings, and the attempts made are still billed.
Each test below takes one sentence from the notice and runs the code in the same
tree that keeps that promise: the returned_to_caller end of the ladder
(OMN-21264, OMN-23165) and the metering that reads such a run. A tree that
carries the notice without that outcome, or a notice that promises something
the outcome no longer does, fails here.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from omnibase_infra.handlers.handler_delegate_human_output import (
    render_delegate_outcome,
)

from omnimarket.nodes.node_metering_summary_compute import (
    HandlerMeteringSummary,
    ModelMeteringSummaryRequest,
    ModelMeteringWindow,
    metering_record_from_row,
)
from omnimarket.nodes.node_onex_setup_effect import cli as onex_setup_cli
from tests.unit.delegation.test_omn21264_returned_to_caller import (
    _BASELINE,
    _cli_envelope,
    _row,
    _terminal,
)

LADDER_NOTICE = getattr(onex_setup_cli, "LADDER_NOTICE", "")


def _summary_of_a_returned_run() -> tuple[Decimal, Decimal, Decimal]:
    row = _row()
    record = metering_record_from_row(row)
    assert record is not None
    summary = HandlerMeteringSummary().handle(
        ModelMeteringSummaryRequest(
            window=ModelMeteringWindow(
                label="run", end=record.occurred_at.replace(year=2027)
            ),
            records=(record,),
            baseline=_BASELINE,
        )
    )
    assert summary.savings_usd is not None
    assert summary.spend_usd is not None
    return summary.savings_usd, summary.spend_usd, Decimal(str(row["cost_usd"]))


def test_a_task_no_model_finishes_goes_back_to_claude_code(tmp_path: Path) -> None:
    assert "goes back to Claude Code and Claude does it as usual" in LADDER_NOTICE
    terminal = _terminal()
    assert terminal.terminal_failure_cause == "returned_to_caller"

    outcome = render_delegate_outcome(_cli_envelope(terminal), state_root=tmp_path)

    assert outcome is not None
    assert outcome.succeeded is False
    assert "do the task in this session" in outcome.stderr[0]


def test_that_task_shows_no_savings() -> None:
    assert "That task shows no savings" in LADDER_NOTICE
    savings, _, _ = _summary_of_a_returned_run()
    assert savings == Decimal("0")


def test_the_attempts_are_still_billed() -> None:
    assert "still billed by their provider" in LADDER_NOTICE
    _, spend, cost = _summary_of_a_returned_run()
    assert cost > 0
    assert spend == cost
