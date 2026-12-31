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
READER_NAME = "The reader who made this reading, never a relay that carried the row."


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
    """The event still says what ran; the declared contract lives on the request."""

    kind: Literal["handoff_verified", "handoff_failed", "handoff_inconclusive"]
    merge_sha: Revision
    worker: Text
    job_id: Text
    real_job: bool
    started_at: AwareDatetime
    command: tuple[Word, ...] = Field(min_length=1)
    verdict: Literal["READY", "BLOCKED"]
    control_failed: bool


class ModelReadingMissing(ModelObservation):
    kind: Literal["reading_missing"]


class ModelReadingRefused(ModelObservation):
    kind: Literal["reading_refused"]
    reader: Text = Field(description=READER_NAME)


class ModelReadingAccepted(ModelObservation):
    kind: Literal["reading_accepted"]
    reader: Text = Field(description=READER_NAME)
    accepted_head: Revision
    proof_head: Revision


class ModelClosed(ModelObservation):
    kind: Literal["closed"]


Observation = Annotated[
    ModelPending
    | ModelGreen
    | ModelRed
    | ModelReplacement
    | ModelMerged
    | ModelAdoption
    | ModelHandoff
    | ModelReadingMissing
    | ModelReadingRefused
    | ModelReadingAccepted
    | ModelClosed,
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
    declared_command: tuple[Word, ...] = Field(min_length=1)
    contract_source: Text
    repair_limit: int = Field(gt=0)
    independent_reader: Text = Field(
        description="The one reader whose verdict counts, never a relay."
    )
    head_writers: tuple[Text, ...] = Field(
        default=(),
        description=(
            "Every name the caller's rows give as writer of the starting head; "
            "exactly one, the writer behind the row and never a relay."
        ),
    )
    repair_history: Literal["from_start", "unknown"] = "unknown"
    history_source: Text | None = Field(
        default=None,
        description="Where a from_start history came from; required with from_start.",
    )
    events: tuple[Observation, ...] = ()

    @model_validator(mode="after")
    def complete_history_names_its_source(self) -> Self:
        if self.repair_history == "from_start" and self.history_source is None:
            raise ValueError("repair_history from_start needs a history_source")
        return self

    @model_validator(mode="after")
    def declared_contract_covers_prefix(self) -> Self:
        if len(self.declared_command) <= len(self.command_prefix):
            raise ValueError("declared command must be longer than the command prefix")
        return self

    @model_validator(mode="after")
    def one_writer_who_is_not_the_reader(self) -> Self:
        writers = {name.casefold() for name in self.head_writers}
        if not writers:
            raise ValueError("the request names no writer of its starting head")
        if len(writers) > 1:
            raise ValueError(
                "the request names two different writers of its starting head"
            )
        if self.independent_reader.casefold() in writers:
            raise ValueError(
                "the writer of the starting head cannot be the independent reader"
            )
        return self
