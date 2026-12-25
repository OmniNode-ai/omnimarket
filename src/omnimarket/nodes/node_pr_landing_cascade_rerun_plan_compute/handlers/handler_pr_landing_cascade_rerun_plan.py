# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cascade reruns of one landing tick (landing controller ``cascade_reruns``).

``HandlerPrLandingCascadeRerunPlan.handle(ModelCascadeRerunPlanRequest) -> ModelCascadeRerunPlan``. Each PR whose companion
(or named blocker) merged or closed this tick is rerun once at its head. The decision saw those PRs pending, so the rerun is
the only action on them this tick: a PR the decision acts on anyway is left to that action, and a PR that awaits a shared base
is left to the next tick. The rerun itself goes out through the GitHub landing effect; the rows carry its outcome.
"""

from __future__ import annotations

from omnimarket.nodes.node_pr_landing_cascade_rerun_plan_compute.models.model_cascade_rerun_plan import (
    ModelCascadeRerun,
    ModelCascadeRerunPlan,
    ModelCascadeRerunPlanRequest,
    ModelCascadeRow,
)


def _short(subject: str) -> str:
    return subject.split("/", 1)[-1]


class HandlerPrLandingCascadeRerunPlan:
    def handle(self, request: ModelCascadeRerunPlanRequest) -> ModelCascadeRerunPlan:
        acted = {_short(a.subject) for a in request.actions if "#" in a.subject}
        waiting = set(request.shared_base_wait)
        reruns: list[ModelCascadeRerun] = []
        skipped: dict[str, str] = {}
        rows: list[ModelCascadeRow] = []
        for short, head in sorted(request.rerun_now.items()):
            if short in acted:
                skipped[short] = "acted"
            elif short in waiting:
                skipped[short] = "shared_base_wait"
            else:
                reruns.append(ModelCascadeRerun(subject=short, head_sha=head))
                res = request.results.get(short)
                if res is not None:
                    rows.append(
                        ModelCascadeRow(
                            subject=short,
                            head_sha=head,
                            outcome=res.outcome,
                            detail=res.detail,
                            elapsed_s=res.elapsed_s,
                        )
                    )
        return ModelCascadeRerunPlan(
            reruns=tuple(reruns), skipped=skipped, rows=tuple(rows)
        )


__all__: list[str] = ["HandlerPrLandingCascadeRerunPlan"]
