# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse a delegation nightly that lets the stability lane gate dev (OMN-25384).

The Delegation Health Check reads the conclusion of the newest run of
delegation-regression-nightly.yml. The gating leg of its golden-tasks job must
measure the dev lane, and every other leg must be alarm-only, so that its red
never turns the run red.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.nodes.node_delegation_gate_lane_check_effect.models.model_delegation_gate_lane_check import (
    ModelDelegationGateLaneCheckRequest,
    ModelDelegationGateLaneCheckResult,
)

NIGHTLY = ".github/workflows/delegation-regression-nightly.yml"
JOB_ID = "golden-tasks"
GATING_LANE = "dev"


class HandlerDelegationGateLaneCheck:
    """EFFECT handler: read the nightly workflow and judge which lane gates."""

    def handle(
        self, request: ModelDelegationGateLaneCheckRequest
    ) -> ModelDelegationGateLaneCheckResult:
        violations = tuple(self._violations(Path(request.repo_root) / NIGHTLY))
        lines = tuple(f"{NIGHTLY}: job {JOB_ID}: {v}" for v in violations) or (
            f"delegation gate lane OK: the gating leg measures {GATING_LANE}",
        )
        return ModelDelegationGateLaneCheckResult(
            status="failure" if violations else "success",
            admitted=not violations,
            exit_code=1 if violations else 0,
            violations=violations,
            output_lines=lines,
        )

    def _violations(self, path: Path) -> list[str]:
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            job = document["jobs"][JOB_ID]
            legs = job["strategy"]["matrix"]["include"]
            lane_env = job["env"]["ONEX_E2E_LANE"]
            gating = [leg for leg in legs if leg["alarm_only"] is False]
            alarm = [leg for leg in legs if leg["alarm_only"] is True]
        except (OSError, yaml.YAMLError, KeyError, TypeError) as exc:
            return [f"cannot read the job's legs ({type(exc).__name__}: {exc})"]
        found: list[str] = []
        if lane_env != "${{ matrix.lane }}":
            found.append("env.ONEX_E2E_LANE must come from matrix.lane")
        if job.get("continue-on-error") != "${{ matrix.alarm_only }}":
            found.append("continue-on-error must come from matrix.alarm_only")
        if len(gating) + len(alarm) != len(legs):
            found.append("every leg needs a boolean alarm_only")
        if not gating or any(leg.get("lane") != GATING_LANE for leg in gating):
            found.append(
                f"every gating leg must measure {GATING_LANE}, and one must exist"
            )
        if not alarm or any(leg.get("lane") == GATING_LANE for leg in alarm):
            found.append("an alarm-only leg for another lane must exist")
        return found
