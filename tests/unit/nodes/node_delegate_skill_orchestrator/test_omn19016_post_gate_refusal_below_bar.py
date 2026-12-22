# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19016 AC1 on the bus-less port.

A verdict applied after the gate (here the measured rubric) flips ``passed`` and
keeps the gate's score, so the attempt read ``at_or_above_bar`` beside a failed
run.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port_mod,
)
from omnimarket.nodes.node_delegation_orchestrator.quality_bar_authority import (
    resolve_required_bar_authority,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_omn19016_shape_veto_stops_the_ladder import (
    _DOCUMENT_START_MARKER,
    _AlwaysAnswers,
    _dispatch,
    _fixture_env,
    _port,
)

pytestmark = pytest.mark.unit

__all__ = ["_fixture_env"]

_ANSWER = (
    f"{_DOCUMENT_START_MARKER}\n"
    "The delegation ladder tries the free local rung first and moves to a "
    "costlier rung only when the quality gate refuses the answer."
)


def _rubric_refusal(result: Any, verdict: Any, *, task_class: str) -> Any:
    assert result.passed is True, "fixture guard: the gate accepts this answer"
    assert result.quality_score >= 0.8
    return result.model_copy(
        update={
            "passed": False,
            "fail_category": "rubric_failed",
            "failure_reasons": ("rubric_failed: names_the_rung",),
            "fallback_recommended": True,
        }
    )


@pytest.mark.usefixtures("_fixture_env")
def test_post_gate_refusal_never_reads_at_or_above_bar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The shared fixture declares no override bounds, so no bar resolves from
    # it. Production classes declare both.
    contract_path = Path(os.environ["TASK_CLASS_CONTRACT_PATH"])
    contract_path.write_text(
        contract_path.read_text().replace(
            "required_bar: 0.8\n",
            "required_bar: 0.8\n      request_override_bounds: {min: 0.0, max: 1.0}\n",
        )
    )
    routing._get_task_class_contract.cache_clear()
    assert resolve_required_bar_authority(task_type="document").required_bar == 0.8
    monkeypatch.setattr(port_mod, "apply_measured_rubric", _rubric_refusal)

    result = _dispatch(_port(_AlwaysAnswers(_ANSWER), tmp_path))

    assert result["status"] == "failed"
    assert result["attempts"]
    for attempt in result["attempts"]:
        assert attempt["quality_gate_passed"] is False
        assert attempt["quality_score"] < 0.8
        assert "at_or_above_bar" not in attempt["acceptance_detail"]
    assert "at_or_above_bar" not in str(result)
