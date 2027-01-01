# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The worker revisions and the attested real uses, read after a merge."""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict


class WorkerRevisionState(StrEnum):
    """One closed set of the protocol."""

    read = "read"
    not_read = "not_read"
    read_other_revision = "read_other_revision"


class UseReading(StrEnum):
    """One closed set of the protocol."""

    read = "read"
    not_read = "not_read"
    none_yet = "none_yet"


class UseOutcome(StrEnum):
    """One closed set of the protocol."""

    qualifies = "qualifies"
    not_qualifying = "not_qualifying"


class ModelWorkerRevision(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    worker: str
    state: WorkerRevisionState
    revision: str | None
    observed_at: AwareDatetime
    contains_merge: bool | None = None
    adopted_at: AwareDatetime | None = None


class ModelRealUse(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    worker: str
    merge_revision: str
    job: str
    observed_at: AwareDatetime
    attested_by_lane: str
    outcome: UseOutcome


class ModelAfterMerge(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    workers: tuple[ModelWorkerRevision, ...]
    use_state: UseReading
    uses: tuple[ModelRealUse, ...]
    expected_job: str | None = None
