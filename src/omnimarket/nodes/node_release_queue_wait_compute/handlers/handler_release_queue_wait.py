# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerReleaseQueueWait: which release jobs have waited past the bound.

COMPUTE handler: no clock read (the request carries the time), no state, no network. The release set
and the default bound come from the node's contract. A job past the bound reads NOT_WORKING whether
or not a runner took it later. No release job, or a time that cannot be true, reads UNKNOWN.
"""

from __future__ import annotations

from importlib import resources

import yaml

from omnimarket.models.model_reading import EnumReadingVerdict
from omnimarket.nodes.node_release_queue_wait_compute.models import (
    EnumBoundSource,
    ModelRecordedJob,
    ModelReleaseJobWait,
    ModelReleaseQueueWaitRequest,
    ModelReleaseQueueWaitResult,
)

CONTRACT = (
    resources.files("omnimarket.nodes.node_release_queue_wait_compute")
    / "contract.yaml"
)
#: Job statuses of a job no runner has taken.
NOT_STARTED_STATUSES = frozenset({"queued", "waiting", "pending", "requested"})
_DECLARED = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["release_queue_wait"]
_BOUND_SECONDS = float(_DECLARED["wait_bound_seconds"])
_RELEASE_LABELS = frozenset(_DECLARED["release_set"]["labels"])
_RELEASE_GROUPS = frozenset(_DECLARED["release_set"]["runner_groups"])


class HandlerReleaseQueueWait:
    """handle(request) -> reading; jobs keep the order of the request."""

    def handle(
        self, request: ModelReleaseQueueWaitRequest
    ) -> ModelReleaseQueueWaitResult:
        override = request.wait_bound_override_seconds
        bound = _BOUND_SECONDS if override is None else override
        jobs = tuple(
            self._judge(row, request, bound)
            for row in request.jobs
            if _RELEASE_LABELS.intersection(row.labels)
            or row.runner_group in _RELEASE_GROUPS
        )
        overdue = tuple(j for j in jobs if j.verdict is EnumReadingVerdict.NOT_WORKING)
        if overdue:
            verdict = EnumReadingVerdict.NOT_WORKING
        elif not jobs or any(j.verdict is EnumReadingVerdict.UNKNOWN for j in jobs):
            verdict = EnumReadingVerdict.UNKNOWN
        else:
            verdict = EnumReadingVerdict.WORKING
        return ModelReleaseQueueWaitResult(
            correlation_id=request.correlation_id,
            verdict=verdict,
            bound_seconds=bound,
            bound_source=EnumBoundSource.CONTRACT
            if override is None
            else EnumBoundSource.OVERRIDE,
            jobs=jobs,
            overdue=overdue,
        )

    def _judge(
        self,
        row: ModelRecordedJob,
        request: ModelReleaseQueueWaitRequest,
        bound: float,
    ) -> ModelReleaseJobWait:
        started_at = None if row.status in NOT_STARTED_STATUSES else row.started_at
        waited = ((started_at or request.now) - row.queued_at).total_seconds()
        if waited < 0:
            verdict = EnumReadingVerdict.UNKNOWN
        elif waited > bound:
            verdict = EnumReadingVerdict.NOT_WORKING
        else:
            verdict = EnumReadingVerdict.WORKING
        return ModelReleaseJobWait(
            repository=row.repository,
            job=row.job,
            started=started_at is not None,
            waited_seconds=waited,
            verdict=verdict,
        )
