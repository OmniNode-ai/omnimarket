# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, result and process-table models of the landing worker kill node (OMN-27681)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelProcessEntry(BaseModel):
    """One process-table entry: ids, state letter and the worker tags of its environment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pid: int
    ppid: int
    pgid: int
    stat: str
    tags: frozenset[str] = frozenset()


class ModelWorkerKillLease(BaseModel):
    """What the lease file of a worker recorded at its start."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pid: int | None = None
    pgid: int | None = None
    tag: str = ""


class ModelWorkerKillAction(BaseModel):
    """One ``kill_worker`` action of the decision; ``lease`` is absent when the lease file is gone."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_id: int
    subject: str
    head_sha: str = ""
    lease: ModelWorkerKillLease | None = None


class ModelWorkerKillRequest(BaseModel):
    """The kills of one tick, for the host that started the workers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    worker_host: str = Field(min_length=1)
    kills: tuple[ModelWorkerKillAction, ...] = ()
    # The stray sweep runs only with both: the controller state's id and the tags of every lease still open.
    state_id: str = ""
    known_tags: frozenset[str] | None = None
    term_wait_s: float = Field(default=5.0, ge=0.0, le=60.0)
    stray_term_wait_s: float = Field(default=2.0, ge=0.0, le=60.0)


class ModelWorkerKillRow(BaseModel):
    """One outcome row, in the kind and outcome the controller writes to its decision log."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["kill_worker", "kill_stray"]
    outcome: Literal["killed", "error", "no-lease-file"]
    detail: str = ""
    subject: str = ""
    head_sha: str = ""
    lease_id: int | None = None
    pid: int | None = None


class ModelWorkerKillResult(BaseModel):
    """The rows of the kills and strays; ``refused`` names why nothing was signalled."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    rows: tuple[ModelWorkerKillRow, ...] = ()
    refused: str = ""
