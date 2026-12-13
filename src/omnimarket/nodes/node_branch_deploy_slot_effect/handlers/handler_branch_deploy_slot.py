# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The handler of node_branch_deploy_slot_effect.

An omnimarket pull request head deploys onto an isolated pre-PR slot, never the shared dev lane (OMN-24027). The handler
first checks that the request names an open pull request of an org repository at exactly that head, then acquires a
slot, composes the head, reads ``/ready`` and the slot descriptor, and releases the slot whatever happened after the
acquire. It reports what the slot said; it does not judge the commit it read.
"""

from __future__ import annotations

from typing import Literal

from omnimarket.models.branch_deploy_slot import (
    ModelBranchDeploySlotReading,
    ModelBranchDeploySlotRequest,
    ModelBranchDeploySlotResult,
)
from omnimarket.nodes.node_branch_deploy_slot_effect.protocols.protocol_prepr_slot import (
    ProtocolOpenHeads,
    ProtocolPreprSlot,
    SlotStepError,
)

#: The repositories whose pull request heads this node composes on a slot.
SLOT_REPOSITORIES: frozenset[str] = frozenset({"omnimarket"})
_DETAIL_MAX_CHARS = 2048


class HandlerBranchDeploySlot:
    """Acquires a slot, composes one open pull request head, reads the slot, and releases it."""

    def __init__(self, slot: ProtocolPreprSlot, open_heads: ProtocolOpenHeads) -> None:
        self._slot = slot
        self._open_heads = open_heads

    def handle(
        self, request: ModelBranchDeploySlotRequest
    ) -> ModelBranchDeploySlotResult:
        refusal = self._refusal(request)
        if refusal:
            return self._result(request, "refused", detail=refusal)
        try:
            slot = self._slot.acquire(request.reason)
        except SlotStepError as exc:
            return self._result(request, "failed", detail=f"acquire: {exc}")
        reading: ModelBranchDeploySlotReading | None = None
        detail = ""
        try:
            self._slot.compose(slot, request.repo, request.head_sha, request.reason)
            ready = self._slot.read_ready(slot)
            commit, image_id = self._slot.read_descriptor(slot)
            reading = ModelBranchDeploySlotReading(
                slot=slot,
                ready=ready,
                composed_commit=commit,
                composed_image_id=image_id,
            )
        except SlotStepError as exc:
            detail = str(exc)
        released, release_detail = self._release(slot, request.reason)
        if release_detail:
            detail = f"{detail}; {release_detail}" if detail else release_detail
        status: Literal["read", "failed"] = (
            "read" if reading is not None and not detail else "failed"
        )
        return self._result(
            request, status, reading=reading, released=released, detail=detail
        )

    def _refusal(self, request: ModelBranchDeploySlotRequest) -> str:
        if request.repo not in SLOT_REPOSITORIES:
            return f"{request.repo} is not a repository this node composes on a slot"
        heads, error = self._open_heads.open_heads(request.repo)
        if error is not None:
            return f"open pull requests of {request.repo} unreadable: {error}"
        head = heads.get(request.pr_number)
        if head is None:
            return f"{request.repo}#{request.pr_number} is not an open pull request"
        if head != request.head_sha:
            return (
                f"{request.repo}#{request.pr_number} is open at {head[:12]}, "
                f"not {request.head_sha[:12]}"
            )
        return ""

    def _release(self, slot: int, reason: str) -> tuple[bool, str]:
        try:
            self._slot.release(slot, reason)
        except SlotStepError as exc:
            return False, f"release: {exc}"
        return True, ""

    @staticmethod
    def _result(
        request: ModelBranchDeploySlotRequest,
        status: Literal["read", "refused", "failed"],
        *,
        reading: ModelBranchDeploySlotReading | None = None,
        released: bool = False,
        detail: str = "",
    ) -> ModelBranchDeploySlotResult:
        return ModelBranchDeploySlotResult(
            correlation_id=request.correlation_id,
            status=status,
            head_sha=request.head_sha,
            reading=reading,
            released=released,
            detail=detail[:_DETAIL_MAX_CHARS],
        )
