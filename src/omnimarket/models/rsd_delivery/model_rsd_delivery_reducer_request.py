# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A single repair and ordered observations from authoritative sources."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Revision = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
Word = Annotated[str, StringConstraints(pattern=r"^\S+$")]


class ModelObservation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    subject: Text
    event_id: Text
    parent: Text | None
    correlation_id: UUID
    observed_at: AwareDatetime
    head_sha: Revision
    source: Text
    actor: Text
    reason: Text


class ModelPending(ModelObservation):
    kind: Literal["check_pending"]


class ModelGreen(ModelObservation):
    kind: Literal["check_green"]
    required: int = Field(gt=0)
    passed: int = Field(gt=0)
    complete: bool

    @model_validator(mode="after")
    def all_passed(self) -> Self:
        if not self.complete or self.passed != self.required:
            raise ValueError("required checks are incomplete")
        return self


class ModelRed(ModelObservation):
    kind: Literal["check_red"]
    failed_check: Text


class ModelReplacement(ModelObservation):
    kind: Literal["head_replaced"]
    new_head: Revision


class ModelMerged(ModelObservation):
    kind: Literal["merged"]
    merge_sha: Revision


class ModelAdoption(ModelObservation):
    kind: Literal["adopted", "adoption_lost", "rollout_failed"]
    merge_sha: Revision
    worker: Text


class ModelHandoff(ModelObservation):
    kind: Literal["handoff_verified", "handoff_failed"]
    merge_sha: Revision
    worker: Text
    job_id: Text
    real_job: bool
    started_at: AwareDatetime
    contract_source: Text
    declared_command: tuple[Word, ...] = Field(min_length=1)
    command: tuple[Word, ...] = Field(min_length=1)
    verdict: Literal["READY", "BLOCKED"]
    control_failed: bool


Observation = Annotated[
    ModelPending
    | ModelGreen
    | ModelRed
    | ModelReplacement
    | ModelMerged
    | ModelAdoption
    | ModelHandoff,
    Field(discriminator="kind"),
]


class ModelRsdDeliveryReducerRequest(BaseModel):
    """The bus adapter supplies a single correlation's ordered snapshot."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    correlation_id: UUID
    evidence_mode: Literal["observation", "simulation"]
    repo: Text = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    pr: int = Field(gt=0)
    ticket: Text
    head_sha: Revision
    command_prefix: tuple[Word, ...] = Field(min_length=1)
    independent_reader: Text
    events: tuple[Observation, ...] = ()
