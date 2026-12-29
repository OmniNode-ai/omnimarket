# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide which evidence authorizes one approval change."""

from __future__ import annotations

import json

from omnimarket.models.overlay_store import (
    EnumOverlayWriteOutcome,
    ModelOverlayWriteReply,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumApprovalEntryState,
    ModelClaimDecision,
    ModelClaimDecisionRequest,
)


def _no_duplicate_member(pairs: list[tuple[str, object]]) -> dict[str, object]:
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ValueError("a member stands twice")
    return members


class HandlerClaimDecision:
    """Decide the evidence for one change without consulting a store or clock."""

    @staticmethod
    def handle(request: ModelClaimDecisionRequest) -> ModelClaimDecision:
        if request.operation == "release":
            entry = request.entry
            if (
                request.listed
                and entry is not None
                and entry.claim_write_id == request.write_id
                and (
                    (request.sending_revision is None and entry.claim_unsent)
                    or (
                        request.sending_revision is not None
                        and request.sending_revision == request.revision
                        and entry.state is EnumApprovalEntryState.SENDING
                    )
                )
            ):
                return ModelClaimDecision(outcome="release")
            return ModelClaimDecision(outcome="keep")
        if request.operation == "confirm":
            reply = request.reply
            if reply is None:
                return ModelClaimDecision(outcome="unknown")
            if (
                reply.write_id == request.write_id
                and reply.overlay_id == request.overlay_id
                and reply.replayed is False
                and reply.outcome is EnumOverlayWriteOutcome.COMMITTED
                and reply.revision == request.revision + 1
            ):
                return ModelClaimDecision(outcome="committed", reply=reply)
            if (
                reply.write_id == request.write_id
                and reply.overlay_id == request.overlay_id
                and reply.replayed is False
                and reply.outcome is EnumOverlayWriteOutcome.CONFLICT
            ):
                return ModelClaimDecision(outcome="refused", reply=reply)
            return ModelClaimDecision(outcome="unknown")
        # collect
        unrelated = 0
        kept: ModelOverlayWriteReply | None = None
        for key, value in request.records:
            key_matches = key is not None and key == request.write_id.encode("utf-8")
            if not key_matches:
                try:
                    decoded = value.decode("utf-8")
                    parsed_pairs = json.loads(decoded, object_pairs_hook=tuple)
                except Exception:
                    parsed_pairs = None
                if isinstance(parsed_pairs, tuple):
                    for pair in parsed_pairs:
                        if (
                            isinstance(pair, tuple)
                            and len(pair) == 2
                            and pair[0] == "write_id"
                            and pair[1] == request.write_id
                        ):
                            return ModelClaimDecision(outcome="unknown")
                unrelated += 1
                continue
            try:
                decoded = value.decode("utf-8")
                payload = json.loads(decoded, object_pairs_hook=_no_duplicate_member)
            except Exception:
                return ModelClaimDecision(outcome="unknown")
            if not isinstance(payload, dict):
                return ModelClaimDecision(outcome="unknown")
            if (
                not isinstance(payload.get("write_id"), str)
                or not isinstance(payload.get("overlay_id"), str)
                or not isinstance(payload.get("outcome"), str)
                or type(payload.get("replayed")) is not bool
                or type(payload.get("revision")) is not int
            ):
                return ModelClaimDecision(outcome="unknown")
            if (
                payload["write_id"] != request.write_id
                or payload["overlay_id"] != request.overlay_id
            ):
                return ModelClaimDecision(outcome="unknown")
            try:
                reply = ModelOverlayWriteReply.model_validate(payload)
            except Exception:
                return ModelClaimDecision(outcome="unknown")
            if kept is None:
                kept = reply
            elif kept != reply:
                return ModelClaimDecision(outcome="unknown")
        if kept is None:
            return ModelClaimDecision(outcome="unknown", unrelated=unrelated)
        return ModelClaimDecision(outcome="answered", reply=kept, unrelated=unrelated)


# The node exports this pure operation to its local claim transitions.
decide_claim = HandlerClaimDecision.handle
