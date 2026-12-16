# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerRemoteLanePrepare: a typed prepare verdict from facts the runner already read (OMN-21414).

Pure: ``handle(request) -> verdict``. A merged or closed PR, or zero branches at a pull head, is terminal (``pr-closed``:
close the queue line). A clone with ``core.bare=true`` and a ``.git`` directory inside is a working-tree clone (OMN-24240). A
sha no remote-tracking branch holds is replaced by its merge-base with the default branch as the probe worktree ref.
"""

from __future__ import annotations

from omnimarket.nodes.node_remote_lane_prepare_compute.models.model_remote_lane_prepare import (
    ModelCloneRead,
    ModelPrepareClone,
    ModelRemoteLanePrepareRequest,
    ModelRemoteLanePrepareVerdict,
)


class HandlerRemoteLanePrepare:
    def handle(
        self, request: ModelRemoteLanePrepareRequest
    ) -> ModelRemoteLanePrepareVerdict:
        closed = (
            request.pr_state in ("merged", "closed") or request.pull_head_branches == 0
        )
        probe_ref, source, probe_reasons = self._probe(request)
        return ModelRemoteLanePrepareVerdict(
            pr_verdict="pr-closed" if closed else "proceed",
            terminal=closed,
            close_queue_line=closed,
            retryable=not closed,
            reasons=(("pr-closed",) if closed else ()) + probe_reasons,
            clone_reads=tuple(self._clone(c) for c in request.clones),
            probe_ref=probe_ref,
            probe_ref_source=source,
        )

    @staticmethod
    def _clone(clone: ModelPrepareClone) -> ModelCloneRead:
        if not clone.core_bare:
            mode = "normal"
        else:
            mode = "working-tree" if clone.dot_git_is_dir else "bare"
        return ModelCloneRead(name=clone.name, mode=mode)

    @staticmethod
    def _probe(
        request: ModelRemoteLanePrepareRequest,
    ) -> tuple[str | None, str, tuple[str, ...]]:
        if request.probe_sha is None:
            return None, "none", ()
        if request.probe_sha_on_remote_branch is False:
            if request.merge_base_with_default:
                return request.merge_base_with_default, "merge-base", ()
            return None, "none", ("probe-sha-unheld-no-merge-base",)
        return request.probe_sha, "sha", ()


__all__: list[str] = ["HandlerRemoteLanePrepare"]
