# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, result and read models of the PR watcher closure reconciler."""

from __future__ import annotations

from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

PrState = Literal["OPEN", "MERGED", "CLOSED"]


class ModelPrNodeState(BaseModel):
    """GitHub's answer for one pull request node id."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: str
    state: PrState
    merged_at: str | None = None
    closed_at: str | None = None
    # What GitHub says it answered for (OMN-28672).
    repository: str | None = None
    pr_number: int | None = None
    base_ref_name: str | None = None


class ModelPrNodeStatesAsk(BaseModel):
    """The node ids of one read, in order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_ids: tuple[str, ...]


class ModelPrNodeStatesAnswered(BaseModel):
    """One typed state per asked id; None when nothing usable answers for it.

    Also accepts the raw ``nodes(ids:)`` list beside the asked ids: each node is
    read by its own identity, never by its place, and a node that names another
    id, or is malformed, leaves only its own id unread (OMN-28672).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    states: dict[str, ModelPrNodeState | None]

    @model_validator(mode="before")
    @classmethod
    def _read_by_identity(cls, data: object) -> object:
        if not isinstance(data, dict) or "nodes" not in data:
            return data
        states: dict[str, ModelPrNodeState | None] = {}
        for node_id, node in zip(data["node_ids"], data["nodes"], strict=True):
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
        return {"states": states}


class ModelPrWatcherClosureReconcileRequest(BaseModel):
    """One reconcile tick over the watcher state file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The watcher state file; the lock and the cursor live beside it.
    state_path: str
    # Watcher keys (``<repo name>#<n>``) the REST open-pulls lists returned this
    # tick. They are open by GitHub's own word and are not read again. The
    # search index is never consulted: a record it still lists is read anyway.
    rest_open_keys: tuple[str, ...] = ()
    # The tick's clock, ISO 8601 UTC; the cursor stamps each read with it.
    now: str
    # Overrides of the contract policy; None takes the contract value.
    batch_size: int | None = Field(default=None, ge=1, le=100)
    max_batches: int | None = Field(default=None, ge=1)


class ModelClosureFlip(BaseModel):
    """One record moved out of the open set."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    state: PrState
    merged_at: str | None = None
    closed_at: str | None = None


class ModelPrWatcherClosureReconcileResult(BaseModel):
    """What one tick read, spent and flipped."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # OPEN records outside the REST open lists that carry a node id.
    candidates: int
    # Records read this tick and GraphQL calls spent (one per batch).
    read_keys: tuple[str, ...]
    calls: int
    flipped: tuple[ModelClosureFlip, ...]
    # OPEN records with no node id: they cannot be batch-read and are named.
    no_node_id: tuple[str, ...]
    # Node ids GitHub answered null for (deleted or unreachable).
    unanswered: tuple[str, ...]
    # Upper bound, in ticks, before every current candidate has been read.
    ticks_to_full_pass: int


__all__ = [
    "ModelClosureFlip",
    "ModelPrNodeState",
    "ModelPrNodeStatesAnswered",
    "ModelPrNodeStatesAsk",
    "ModelPrWatcherClosureReconcileRequest",
    "ModelPrWatcherClosureReconcileResult",
    "PrState",
]
