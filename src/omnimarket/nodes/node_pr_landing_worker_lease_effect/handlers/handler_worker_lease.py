# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_pr_landing_worker_lease_effect, spawn half (OMN-27680).

Ported from the landing controller script's dispatch_worker and companion_rebuild branches, spawn_worker and
preflight_resume. A start is refused in the controller's order: deferred, claim refused, head moved. It is then
refused as not_placed when the target holds no clone of the repository; only then are the brief written and the detached
worker started. The row's kind is the controller's own, and so is every outcome except not_placed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from omnimarket.enums.enum_worker_not_placed_cause import EnumWorkerNotPlacedCause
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

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

# A Protocol is the container's service key; it is never instantiated here.
STORE_PROTOCOL: type[Any] = ProtocolWorkerLeaseStore
STARTER_PROTOCOL: type[Any] = ProtocolDetachedStarter
PRODUCER_PROTOCOL: type[Any] = ProtocolCompanionProducer


class HandlerWorkerLease:
    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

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
        # A cause brief names its source repository; a pull request's subject does.
        repo = str(r.brief.get("repo") or short.partition("#")[0]).rpartition("/")[2]
        if r.cloned_repos is not None and repo not in r.cloned_repos:
            return (
                "not_placed",
                f"{EnumWorkerNotPlacedCause.NO_CLONE}: the target holds no clone of {repo}",
            )
        store: ProtocolWorkerLeaseStore = self._container.get_service(STORE_PROTOCOL)
        starter: ProtocolDetachedStarter = self._container.get_service(STARTER_PROTOCOL)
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
            "resume_patch": store.find_resume_patch(short, r.head_sha, r.lease_id),
        }
        if r.avoid_hosts:
            brief["avoid_hosts"] = sorted(set(r.avoid_hosts))
        store.write_brief(r.lease_id, brief)
        started = starter.start(r.lease_id, r.subject)
        if started.pid:
            return "spawned", f"pid={started.pid}"
        return "spawn-failed", started.spawn_error

    def _rebuild(self, r: ModelWorkerLeaseRequest) -> tuple[str, str]:
        key = r.rebuild_key
        producer: ProtocolCompanionProducer = self._container.get_service(
            PRODUCER_PROTOCOL
        )
        store: ProtocolWorkerLeaseStore = self._container.get_service(STORE_PROTOCOL)
        status, detail = producer.deliver(
            {"rebuild_key": key, "subject": r.subject, "head_sha": r.head_sha}
        )
        receipt = (
            {"key": key, "status": "delivered", "run_id": detail}
            if status == "delivered"
            else {"key": key, "status": "failed", "why": detail}
        )
        store.write_rebuild_receipt(key, receipt)
        return status, detail
