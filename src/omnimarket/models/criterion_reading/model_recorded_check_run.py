# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One recorded run of one lab check, and the question the sprint closer asks of it (OMN-28442).

A check whose command is ``onex lab-work run`` needs a lab host, so the runtime never starts it. A recorder on a
lab host runs it at the merged revision and publishes this record; the closer decides from the record.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# The label of a check that binds no criterion, so that the record's label is never left out.
UNBOUND_LABEL = "unbound"


class _Frozen(BaseModel):
    """A record, not a workbench: built once, never mutated."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelRecordedCheckRun(_Frozen):
    """One run of one check of one ticket's contract on a lab host."""

    ticket_id: str = Field(pattern=r"^OMN-[0-9]+$")
    label: str = Field(pattern=rf"^(AC[0-9]+[a-z]?|{UNBOUND_LABEL})$")
    evidence_id: str = Field(min_length=1)
    # The command as the ticket's contract states it, before any substitution.
    command: str = Field(min_length=1)
    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    host: str = Field(min_length=1)
    started_at: AwareDatetime
    ended_at: AwareDatetime
    exit_code: int
    producer_lane: str = Field(min_length=1)

    @model_validator(mode="after")
    def _names_things(self) -> ModelRecordedCheckRun:
        for name in ("evidence_id", "command", "host", "producer_lane"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} is not blank; it names a concrete thing")
        if self.ended_at < self.started_at:
            raise ValueError("ended_at is not earlier than started_at")
        return self


class ModelRecordedRunSettings(_Frozen):
    """The ``sprint_closer_recorded_run`` record of the settings store."""

    recorded_run_max_age_s: int = Field(
        ge=1,
        description="Seconds since the run ended after which it answers no check.",
    )
    writer_lookback_s: int = Field(
        ge=1,
        description="Seconds before the first merged change from which claim rows name the writing lanes.",
    )


class EnumRecordedRunReason(StrEnum):
    """Why a lab check is or is not answered. Unread is never reported as absent."""

    ANSWERED = "answered"
    RECORDS_UNREAD = "records_unread"
    NO_RECORDED_RESULT = "no_recorded_result"
    OTHER_COMMAND = "other_command"
    NONZERO_EXIT = "nonzero_exit"
    CHANGES_UNREAD = "changes_unread"
    NO_MERGED_CHANGE = "no_merged_change"
    NO_REVISION = "no_revision"
    REVISION_LACKS_CHANGE = "revision_lacks_change"
    CONTAINMENT_UNREAD = "containment_unread"
    LIMIT_UNREAD = "limit_unread"
    TOO_OLD = "too_old"
    WRITERS_UNREAD = "writers_unread"
    NO_WRITER_RECORDED = "no_writer_recorded"
    PRODUCED_BY_WRITER = "produced_by_writer"


class ModelRecordedRunChange(_Frozen):
    """One merged change of the ticket, and whether the run's revision contains it; None when unread."""

    repository: str
    name: str
    contained: bool | None


class ModelRecordedRunQuestion(_Frozen):
    """Everything the decision reads about one check: nothing else is read."""

    ticket_id: str
    label: str
    evidence_id: str
    command: str
    # The newest record of this ticket, label and evidence id.
    run: ModelRecordedCheckRun | None
    records_error: str | None
    # Every merged change of the ticket; None when the list could not be read.
    changes: tuple[ModelRecordedRunChange, ...] | None
    max_age_s: int | None
    limit_error: str | None
    # The lanes that wrote a merged change; None when they could not be read.
    writer_lanes: tuple[str, ...] | None
    now: AwareDatetime


class ModelRecordedRunAnswer(_Frozen):
    """Whether the record answers the check, and the reason in words."""

    evidence_id: str
    label: str
    reason: EnumRecordedRunReason
    detail: str


__all__ = [
    "UNBOUND_LABEL",
    "EnumRecordedRunReason",
    "ModelRecordedCheckRun",
    "ModelRecordedRunAnswer",
    "ModelRecordedRunChange",
    "ModelRecordedRunQuestion",
    "ModelRecordedRunSettings",
]
