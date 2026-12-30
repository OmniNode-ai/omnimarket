# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rerun turn of a landing tick (shared-base handler, the rerun branch).

``HandlerPrLandingRerunTurn.handle(ModelRerunTurnRequest) -> ModelRerunTurnAnswer``. A member head the node reruns because its
cause's fix merged into the member's own base is updated from that base instead, since a rerun replays the original merge
ref, which predates the fix. The answer names the next write; once the effect's outcomes are in, it names the row. An update
that did not take (already current with the base) falls back to the rerun, and the row says both.
"""

from __future__ import annotations

from omnimarket.nodes.node_pr_landing_rerun_request_compute.models.model_rerun_turn import (
    ModelRerunTurnAnswer,
    ModelRerunTurnRequest,
    ModelTurnRow,
)

UPDATE_TOOK = ("updated", "head-moved")


class HandlerPrLandingRerunTurn:
    def handle(self, request: ModelRerunTurnRequest) -> ModelRerunTurnAnswer:
        short = request.subject.split("/", 1)[-1]
        head = request.head_sha or request.live_head
        fix = request.fix_updates.get(short)
        if request.kind != "rerun" or fix is None or fix.head_sha != request.head_sha:
            if request.rerun_result is None:
                return ModelRerunTurnAnswer(next_action="rerun", head_sha=head)
            return ModelRerunTurnAnswer(
                next_action="done",
                head_sha=head,
                row=ModelTurnRow(
                    kind=request.kind,
                    outcome=request.rerun_result.outcome,
                    detail=request.rerun_result.detail,
                ),
            )
        up = request.update_result
        if up is None:
            return ModelRerunTurnAnswer(
                next_action="update_branch", head_sha=head, fix=fix.fix
            )
        if up.outcome in UPDATE_TOOK:
            return ModelRerunTurnAnswer(
                next_action="done",
                head_sha=head,
                fix=fix.fix,
                row=ModelTurnRow(
                    kind="update_branch",
                    outcome=up.outcome,
                    detail=f"cause fix {fix.fix} merged: {up.detail}"[
                        : request.row_detail_chars
                    ],
                ),
            )
        rr = request.rerun_result
        if rr is None:
            return ModelRerunTurnAnswer(next_action="rerun", head_sha=head, fix=fix.fix)
        merged = f"update-branch {up.outcome}: {up.detail}; {rr.detail}"[
            : request.row_detail_chars
        ]
        return ModelRerunTurnAnswer(
            next_action="done",
            head_sha=head,
            fix=fix.fix,
            row=ModelTurnRow(
                kind="rerun",
                outcome=rr.outcome,
                detail=f"cause fix {fix.fix} merged: {merged}"[
                    : request.row_detail_chars
                ],
            ),
        )


__all__: list[str] = ["HandlerPrLandingRerunTurn"]
