# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared GitHub event payload models for cross-node consumption.

The ``onex.evt.github.pr-merged.v1`` event is published by the
``pr-merged-publisher`` GHA workflow on every repo when a PR merges (OMN-13226 /
T2) and consumed by ``node_pr_merged_projection`` (OMN-13227 / T3), which
materializes it into the ``pr_merged_events`` projection so the per-machine
worktree reaper (OMN-13228 / T4) can poll
``GET /projection/onex.evt.github.pr-merged.v1?since=<cursor>`` to discover newly
merged PRs and reap their worktrees.

Projection consumers import the payload model from here instead of reaching into
the node's private handler module.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field

# Namespace of the deterministic pr-merged event id. Every producer that is not
# the Actions publisher (the webhook fold, the git mirror) derives its id from
# (repo, pr_number, merge sha) here, so one merge seen by two of them is one
# projection row.
PR_MERGED_EVENT_NAMESPACE = uuid.UUID("5b0d6c1e-8f3a-4f5e-9c2d-14375a192490")


def pr_merged_event_id(repo: str, pr_number: int, merge_sha: str) -> uuid.UUID:
    """UUIDv5 of ``<repo>#<pr_number>@<merge_sha>`` in the pr-merged namespace."""
    return uuid.uuid5(PR_MERGED_EVENT_NAMESPACE, f"{repo}#{pr_number}@{merge_sha}")


VERIFY_ON_MERGE_NAMESPACE = "onex:omnimarket:dod-verify-on-merge:"


def merge_verification_id(event_id: str) -> uuid.UUID:
    """Identity of the hosted verification for one PR merge notification."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"{VERIFY_ON_MERGE_NAMESPACE}{event_id}")


class ModelPrMergedEvent(BaseModel):
    """Inbound payload of ``onex.evt.github.pr-merged.v1``.

    Mirrors the canonical payload built by ``scripts/publish_pr_merged_event.py``
    (``build_payload``): the publisher emits ``{event_id, topic, repo, branch,
    pr_number, ticket, merged_at, published_at}``. The projection materializes
    the worktree-matching subset ``{repo, branch, pr_number, ticket, merged_at}``
    plus the publisher ``event_id`` (the dedup key) into the projection row.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    event_id: str = Field(..., min_length=1)
    repo: str = Field(..., min_length=1)
    branch: str = Field(..., min_length=1)
    pr_number: int = Field(..., ge=1)
    ticket: str = Field(default="")
    merged_at: str = Field(..., min_length=1)
    published_at: str | None = Field(default=None)


__all__ = [
    "PR_MERGED_EVENT_NAMESPACE",
    "VERIFY_ON_MERGE_NAMESPACE",
    "ModelPrMergedEvent",
    "merge_verification_id",
    "pr_merged_event_id",
]
