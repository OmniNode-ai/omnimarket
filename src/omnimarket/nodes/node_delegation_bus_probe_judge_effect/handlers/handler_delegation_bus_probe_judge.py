# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Judge one delegation terminal of a bus probe into a board probe result.

handle takes a delegation-completed or delegation-failed delivery. A delivery whose correlation id is not a bus probe's
returns None (the runtime publishes nothing). A probe's terminal is judged from typed fields only: completed, quality
passed, content holding the expected word, a cost and a latency inside the bound is PASS; a failed terminal, a quality
failure, a missing answer, a missing cost or a late answer is FAIL with its own reason. A probe whose terminal never arrives has no event to judge; the
board's freshness reading of the projection is what turns that silence red.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import yaml

from omnimarket.models.delegation_bus_probe import decode_probe_issued_at
from omnimarket.nodes.node_delegation_bus_probe_judge_effect.models import (
    ModelBoardProbeResult,
    ModelDelegationBusProbeTerminal,
)

_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"


def _rules(contract_path: Path) -> dict[str, object]:
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    return dict(raw["probe_rules"])


def _cost(value: object) -> float | None:
    """The terminal's cost as a usable amount; a free run's zero is a cost, an absent one is not."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


class HandlerDelegationBusProbeJudge:
    """Over the terminal, the contract's probe_rules and the build sha it is given."""

    def __init__(self, *, build_sha: str = "unknown") -> None:
        rules = _rules(_CONTRACT_PATH)
        self._rules = rules
        self._sha = build_sha.strip() or "unknown"

    def handle(
        self, request: ModelDelegationBusProbeTerminal
    ) -> ModelBoardProbeResult | None:
        try:
            correlation_id = UUID(str(request.payload.get("correlation_id")))
        except ValueError:
            return None
        issued_at = decode_probe_issued_at(correlation_id)
        if issued_at is None:
            return None
        rules = self._rules
        observed_at = (request.observed_at or datetime.now(UTC)).astimezone(UTC)
        payload = request.payload
        content = str(payload.get("content") or "")
        latency_ms = payload.get("latency_ms")
        completed = request.topic.endswith("delegation-completed.v1")
        reasons: list[str] = []
        if not completed:
            reasons.append("terminal-failed")
        elif payload.get("quality_passed") is not True:
            reasons.append("quality-not-passed")
        if completed and not content.strip():
            reasons.append("result-dropped")
        elif (
            completed
            and str(rules["expected_substring"]).lower() not in content.lower()
        ):
            reasons.append("wrong-answer")
        cost = _cost(payload.get("cumulative_attempt_cost"))
        if completed and cost is None:
            reasons.append("cost-missing")
        bound_seconds = int(str(rules["bound_seconds"]))
        elapsed = (
            float(latency_ms) / 1000.0
            if isinstance(latency_ms, int | float)
            else (observed_at - issued_at).total_seconds()
        )
        if elapsed > bound_seconds:
            reasons.append("over-bound")
        outcome = "FAIL" if reasons else "PASS"
        return ModelBoardProbeResult(
            check_id=str(rules["check_id"]),
            subject_kind="runtime",
            subject=str(rules["subject"]),
            repo="omnimarket",
            sha=self._sha,
            surface_instance=str(rules["surface_instance"]),
            execution_id=str(correlation_id),
            outcome=outcome,
            reasons=reasons or ["ok"],
            evidence_items=[
                f"topic={request.topic or 'unknown'}",
                f"model_used={payload.get('model_used') or 'none'}",
                f"elapsed_s={elapsed:.1f}",
                f"cost_usd={'none' if cost is None else format(cost, '.6f')}",
                f"issued_at={issued_at.isoformat()}",
            ],
            finished_at=observed_at,
        )


__all__: list[str] = ["HandlerDelegationBusProbeJudge"]
