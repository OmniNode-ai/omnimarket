# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Finish or port: a change to a frozen repository ends where it started only when it began before the ruling or only shrinks."""

from __future__ import annotations

from datetime import datetime

from ..models.model_frozen_repo_change_verdict import (
    EnumChangeVerdict,
    ModelFrozenRepoChangeRequest,
    ModelFrozenRepoChangeResult,
)


class HandlerFrozenRepoChangeVerdict:
    def handle(
        self, request: ModelFrozenRepoChangeRequest
    ) -> ModelFrozenRepoChangeResult:
        if request.pull_request_open and request.opened_at is not None:
            opened = request.opened_at.replace("Z", "+00:00")
            ruling = datetime.fromisoformat(request.ruling_time.replace("Z", "+00:00"))
            if datetime.fromisoformat(opened) < ruling:
                return ModelFrozenRepoChangeResult(
                    verdict=EnumChangeVerdict.FINISH,
                    reasons=("pull request already open before ruling time",),
                )

        reasons: list[str] = []
        for file in request.files:
            if file.status == "added":
                reasons.append(
                    f"file {file.path} was added, "
                    "port it to omnimarket as a node and delete the frozen copy (deletions pass)"
                )

        total_added = sum(f.added for f in request.files)
        total_deleted = sum(f.deleted for f in request.files)
        if total_added > total_deleted:
            reasons.append(
                f"change adds more lines than it removes (+{total_added}/-{total_deleted}), "
                "port it to omnimarket as a node and delete the frozen copy (deletions pass)"
            )

        if reasons:
            return ModelFrozenRepoChangeResult(
                verdict=EnumChangeVerdict.MOVE_TO_MARKET,
                reasons=tuple(reasons),
            )

        return ModelFrozenRepoChangeResult(
            verdict=EnumChangeVerdict.FINISH,
            reasons=("the change adds no file and adds no more lines than it deletes",),
        )
