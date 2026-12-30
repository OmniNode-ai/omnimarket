# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the lease revoke node is asked and what it returns (OMN-27683).

The request carries what the controller's eight pre-decision revocations read: the open leases, the process-table probe of each
worker, the worker files the snapshot step read (as typed facts, never a path), the PR heads read exactly, and the scope the
settings store declares. The result carries the revoked lease ids, one row per revocation, the journal rows the controller
appends to its worker-failures and push-failed records, and the worker results the decision may still read.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ModelRevokeLease(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_id: int
    pr: str = Field(..., min_length=1)
    dispatch_head: str = ""
    deadline_at: str = ""
    engine: str = ""
    revoked: bool = False
    result_recorded_at: str | None = None


class ModelRevokeProbe(BaseModel):
    """The process-table reading of one worker: its process group and its tagged processes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_id: int
    group_alive: bool
    tagged_alive: bool


class ModelRevokeFiles(BaseModel):
    """What one worker's directory held when the snapshot step read it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_id: int
    limit_exit: bool = Field(
        default=False,
        description="The engine's closing lines name a usage limit or a sandbox failure and no result was written.",
    )
    push_failed: dict[str, Any] | None = None
    judge_review: bool = False
    result_file: dict[str, Any] | None = Field(
        default=None, description="The worker's result file as written."
    )
    valid_result: bool = Field(
        default=False, description="The result file validates as a worker result."
    )
    no_result_diagnostic: bool = False
    worker_input: str = ""


class ModelRevokeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(..., min_length=1)
    now: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
    leases: list[ModelRevokeLease]
    probes: list[ModelRevokeProbe]
    files: list[ModelRevokeFiles] = Field(default_factory=list)
    results: list[dict[str, Any]] = Field(default_factory=list)
    exact_heads: dict[str, str] = Field(
        default_factory=dict, description="repo#n to the head GitHub has now."
    )
    snapshot_heads: dict[str, str] = Field(default_factory=dict)
    out_of_scope: dict[str, str] = Field(default_factory=dict)
    excused: list[str] = Field(default_factory=list)


class ModelRevokeRow(BaseModel):
    """One revocation: kind ``lease_revoke``, outcome ``revoked``, and the controller step that took it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = "lease_revoke"
    outcome: str = "revoked"
    lease_id: int
    cause: str


class ModelRevokeResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    revoked_lease_ids: list[int]
    rows: list[ModelRevokeRow]
    worker_failure_rows: list[dict[str, Any]]
    push_failed_rows: list[dict[str, Any]]
    kept_results: list[dict[str, Any]]


__all__ = [
    "ModelRevokeFiles",
    "ModelRevokeLease",
    "ModelRevokeProbe",
    "ModelRevokeRequest",
    "ModelRevokeResult",
    "ModelRevokeRow",
]
