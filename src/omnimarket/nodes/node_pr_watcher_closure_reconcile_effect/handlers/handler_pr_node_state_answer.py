# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a ``nodes(ids:)`` answer node by node, by identity and never by place (OMN-28672)."""

from __future__ import annotations

from pydantic import ValidationError

from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.models.model_pr_watcher_closure_reconcile import (
    ModelPrNodeState,
    ModelPrNodeStatesAnswer,
    ModelPrNodeStatesAnswered,
)


class HandlerPrNodeStateAnswer:
    """A node that names another id, or is malformed, leaves only its own id unread."""

    def handle(self, request: ModelPrNodeStatesAnswer) -> ModelPrNodeStatesAnswered:
        states: dict[str, ModelPrNodeState | None] = {}
        for node_id, node in zip(request.node_ids, request.nodes, strict=True):
            states[node_id] = None
            if not isinstance(node, dict) or node.get("id") != node_id:
                continue
            repository = node.get("repository")
            if repository is not None and not isinstance(repository, dict):
                continue
            try:
                states[node_id] = ModelPrNodeState.model_validate(
                    {
                        "node_id": node_id,
                        "state": node.get("state"),
                        "merged_at": node.get("mergedAt"),
                        "closed_at": node.get("closedAt"),
                        "repository": (repository or {}).get("nameWithOwner"),
                        "pr_number": node.get("number"),
                        "base_ref_name": node.get("baseRefName"),
                    }
                )
            except ValidationError:
                continue
        return ModelPrNodeStatesAnswered(states=states)


__all__ = ["HandlerPrNodeStateAnswer"]
