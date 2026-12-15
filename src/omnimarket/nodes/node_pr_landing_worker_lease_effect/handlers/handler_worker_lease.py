# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_pr_landing_worker_lease_effect, spawn half (OMN-27680).

Ported from the landing controller script's dispatch_worker and companion_rebuild branches, spawn_worker and
preflight_resume. A start is refused in the controller's order: deferred, claim refused, head moved; only then are the
brief written and the detached worker started. The row's kind and outcome are the controller's own.
"""

from __future__ import annotations

from omnimarket.nodes.node_pr_landing_worker_lease_effect.handlers.default_ports import (
    InMemoryWorkerLeaseStore,
    UnwiredStarter,
)
from omnimarket.nodes.node_pr_landing_worker_lease_effect.models.model_worker_lease import (
    ModelWorkerLeaseRequest,
    ModelWorkerLeaseResult,
    ModelWorkerLeaseRow,
)
from omnimarket.nodes.node_pr_landing_worker_lease_effect.protocols.protocol_worker_lease import (
    ProtocolCompanionProducer,
    ProtocolDetachedStarter,
    ProtocolWorkerLeaseStore,
)

NO_PRODUCER = "no producer wired (T6)"


class HandlerWorkerLease:
    def __init__(
        self,
        store: ProtocolWorkerLeaseStore | None = None,
        starter: ProtocolDetachedStarter | None = None,
        producer: ProtocolCompanionProducer | None = None,
    ) -> None:
        self._store = store if store is not None else InMemoryWorkerLeaseStore()
        self._starter = starter if starter is not None else UnwiredStarter()
        self._producer = producer

    def handle(self, request: ModelWorkerLeaseRequest) -> ModelWorkerLeaseResult:
        if request.operation == "companion_rebuild":
            outcome, detail = self._rebuild(request)
            kind = "companion_rebuild"
        else:
            outcome, detail = self._dispatch(request)
            kind = "dispatch_worker"
        return ModelWorkerLeaseResult(
            row=ModelWorkerLeaseRow(
                kind=kind,
                subject=request.subject,
                head_sha=request.head_sha,
                lease_id=request.lease_id if kind == "dispatch_worker" else None,
                outcome=outcome,
                detail=detail,
            )
        )

    def _dispatch(self, r: ModelWorkerLeaseRequest) -> tuple[str, str]:
        if r.defer_reason:
            return "deferred", r.defer_reason
        if r.claim_refused_why:
            return "claim-refused", r.claim_refused_why
        if r.live_head and r.live_head != r.head_sha:
            return (
                "head-moved",
                f"{r.subject} is at {r.live_head[:10]}, not the {r.head_sha[:10]} "
                "this tick decided on; no worker starts on a superseded head",
            )
        short = r.short or r.subject
        brief: dict[str, object] = {
            "brief": r.brief,
            "short": short,
            "lease_id": r.lease_id,
            "head_sha": r.head_sha,
            "head_ref": r.head_ref,
            "worker_input": r.worker_input,
            "pr_title": r.pr_title,
            "ladder_index": r.ladder_index,
            "open_check_fixes": r.open_check_fixes,
            "absent_required": r.absent_required,
            "known_check_fixes": r.known_check_fixes,
            "resume_patch": self._store.find_resume_patch(
                short, r.head_sha, r.lease_id
            ),
        }
        if r.avoid_hosts:
            brief["avoid_hosts"] = sorted(set(r.avoid_hosts))
        self._store.write_brief(r.lease_id, brief)
        started = self._starter.start(r.lease_id, r.subject)
        if started.pid:
            return "spawned", f"pid={started.pid}"
        return "spawn-failed", started.spawn_error

    def _rebuild(self, r: ModelWorkerLeaseRequest) -> tuple[str, str]:
        key = r.rebuild_key
        if self._producer is None:
            status, detail = "failed", NO_PRODUCER
        else:
            status, detail = self._producer.deliver(
                {"rebuild_key": key, "subject": r.subject, "head_sha": r.head_sha}
            )
        receipt = (
            {"key": key, "status": "delivered", "run_id": detail}
            if status == "delivered"
            else {"key": key, "status": "failed", "why": detail}
        )
        self._store.write_rebuild_receipt(key, receipt)
        return status, detail
