# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus shapes of the lab work serve process (OMN-20105, moved here by OMN-28431)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .model_lab_work_unit import WorkKind


class ModelLabWorkTopics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str
    success: str
    failure: str
    capacity: str
    taken: str
    cadence_seconds: int
    #: How the caller reads the capacity and terminal topics. Only ``ungrouped``
    #: exists: the caller joins no consumer group, so it leaves none behind.
    caller_subscription_mode: Literal["ungrouped"]


class ModelLabWorkCommandFailure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str = "failed"
    work_unit_id: str = ""
    host: str = ""
    lane: str = ""
    repo: str = ""
    commit_sha: str = ""
    kind: WorkKind = "other"
    duration_seconds: float = 0.0
    error_message: str = Field(default="", max_length=2000)
    #: The command envelope's own correlation id, echoed so a caller that put
    #: its run's id on the command can match the terminal to the run.
    correlation_id: str = ""
    #: The host the command was addressed to and the digest of its request. An older
    #: consumer refuses both, so an unset one is left off the wire, never sent null.
    target_host: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    request_digest: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


__all__ = ["ModelLabWorkCommandFailure", "ModelLabWorkTopics"]
