# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19016 AC1: no terminal says ``at_or_above_bar`` beside a failed verdict.

The captured ``f037b9be`` READY transcript no longer produces the pair, because
the heuristic veto zeroes its score. Other refusals still did: the gate's
no-adequacy-authority refusal, a failed deterministic check in a band with more
passes than failures, and any verdict applied after the gate keep a score at or
above the bar while ``passed`` is false.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.enums.enum_quality_score_comparison import (
    EnumQualityScoreComparison,
)

from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models import (
    ModelQualityGateInput,
)
from tests.unit.delegation.test_truthful_gate_verdict_omn15464 import (
    OBSERVED_BAR,
    _handler_ready_for_gate,
)

pytestmark = pytest.mark.unit

_RECEIPT = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "fixtures"
        / "receipts"
        / "omn19016_ready_probe_f037b9be.json"
    ).read_text(encoding="utf-8")
)["request"]

_SENTENCE = "The change adds one field to the record and keeps the old readers working."


def _gate_inputs() -> dict[str, dict[str, object]]:
    return {
        "captured_ready_transcript": {
            "task_type": _RECEIPT["task_type"],
            "llm_response_content": _RECEIPT["llm_response_content"],
            "dod_deterministic": tuple(_RECEIPT["dod_deterministic"]),
            "dod_heuristic": tuple(_RECEIPT["dod_heuristic"]),
        },
        "no_adequacy_authority": {
            "task_type": "document",
            "llm_response_content": _SENTENCE,
            "dod_deterministic": ("response_non_empty",),
            "dod_heuristic": ("no_refusal",),
        },
        "deterministic_band": {
            "task_type": "code_generation",
            "llm_response_content": (
                "Here you go:\n```python\ndef f():\n    return undefined_thing\n```"
            ),
            "dod_deterministic": (
                "compiles_without_errors",
                "code_artifact_present",
                "names_resolve",
                "final_artifact_only",
            ),
            "dod_heuristic": ("no_refusal",),
        },
    }


@pytest.mark.parametrize("case", sorted(_gate_inputs()))
def test_failed_terminal_never_reads_at_or_above_bar(case: str) -> None:
    correlation_id = uuid4()
    result = delta(
        ModelQualityGateInput(correlation_id=correlation_id, **_gate_inputs()[case])
    )
    assert result.passed is False, "fixture guard: the gate refuses this answer"

    events = _handler_ready_for_gate(correlation_id).handle_gate_result(
        result, max_escalation_attempts=0
    )
    terminal = next(e for e in events if hasattr(e, "score_vs_required_bar"))

    assert terminal.quality_passed is False
    assert terminal.required_quality_bar == pytest.approx(OBSERVED_BAR)
    assert terminal.score_vs_required_bar is EnumQualityScoreComparison.BELOW_BAR
    assert "at_or_above_bar" not in terminal.failure_reason
    assert terminal.failure_reason.startswith(
        ("acceptance_criteria_failed:", "pre_filter_rejected:")
    )
    assert terminal.failed_acceptance_criteria == result.failure_reasons


def test_reason_of_a_zeroed_refusal_does_not_blame_the_bar() -> None:
    result = delta(
        ModelQualityGateInput(
            correlation_id=uuid4(), **_gate_inputs()["captured_ready_transcript"]
        )
    )
    handler_reason = HandlerDelegationWorkflow._score_vs_bar_reason
    from tests.unit.delegation.test_truthful_gate_verdict_omn15464 import _authority

    reason = handler_reason(result, _authority(), pre_filter_rejected=False)

    assert reason.startswith("acceptance_criteria_failed:")
    assert "deciding_rules=semantic_adequacy" in reason
