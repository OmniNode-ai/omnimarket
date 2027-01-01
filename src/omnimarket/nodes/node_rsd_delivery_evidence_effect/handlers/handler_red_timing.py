# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep the two clocks separate. Only the injected compute owns the comparison."""

from omnimarket.models.model_github_gateway_io import ModelCommitCheckRunsResult
from omnimarket.nodes.node_rsd_delivery_evidence_effect.container.container_delivery_reads import (
    HandlerRequiredRollup,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelRedTiming,
    ModelRedTimingRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_required_rollup import (
    ModelRequiredRollup,
    RequiredListUnreadError,
)


class HandlerRedTiming:
    """The end of each red check and the starts of the checks still running."""

    def handle(self, request: ModelRedTimingRequest) -> ModelRedTiming:
        return ModelRedTiming(timing=self.red_timing(**dict(request)))

    @staticmethod
    def red_timing(
        rollup: ModelRequiredRollup, jobs: ModelCommitCheckRunsResult, head: str
    ) -> dict[str, tuple[str, tuple[str, ...]]]:
        if (
            (jobs.repo, jobs.head_sha) != (rollup.repo, head)
            or jobs.truncated
            or jobs.check_name is not None
        ):
            raise RequiredListUnreadError("red_subject_unread")
        names = set(rollup.required_names)
        if not names.issuperset(rollup.pending_names) or not names.issuperset(
            rollup.failing_contexts
        ):
            raise RequiredListUnreadError("red_scope_unread")

        def stamp(name: str, *, pending: bool) -> str:
            runs = [run for run in jobs.check_runs if run.name == name]
            if not runs:
                return ""
            job = HandlerRequiredRollup.latest_named_run(runs)
            if pending:
                return (job.started_at or "") if job.status != "completed" else ""
            return (job.completed_at or "") if job.status == "completed" else ""

        starts = tuple(stamp(name, pending=True) for name in rollup.pending_names)
        return {
            name: (stamp(name, pending=False), starts)
            for name in rollup.failing_contexts
        }
