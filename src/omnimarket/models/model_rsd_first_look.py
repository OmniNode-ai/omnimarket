# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The first look at a complete contract: the call, the stored record and the count (OMN-28620).

Observation only. Nothing here refuses, and no record changes a hand-over or a job.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_binds_entry_answer import ModelBindsEntryAnswer


class EnumFirstLookBase(StrEnum):
    READ = "read"
    ABSENT = "absent"  # the contract is new in this change
    UNREAD = "unread"  # not the same as absent: nothing can be judged against it


class EnumFirstLookPhase(StrEnum):
    FIRST_LOOK = "first_look"
    SECOND_ANSWER = "second_answer"
    CORRECTION = "correction"


class EnumFirstLookOutcome(StrEnum):
    JUDGED = "judged"
    NOT_JUDGED = "not_judged"
    MISSING = "missing"  # no contract: never a pass, and not the first look
    DRAFT = "draft"  # not looked at and not stored
    LINKED = "linked"  # a correction: linked to the first look, not judged


class EnumFirstLookStep(StrEnum):
    """What the caller does next; the decision is made here, the act is the effect's."""

    ASK_RULE = "ask_rule"
    CLAIM = "claim"  # the one first look of this assignment revision
    APPEND = "append"
    NOTHING = "nothing"


class ModelFirstLookCall(BaseModel):
    """One explicit "this contract is complete now", by whoever writes the contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str = Field(pattern=r"^OMN-[0-9]+$")
    run_id: str = Field(min_length=1)
    assignment_revision: str = Field(min_length=1)
    rule_commit: str = Field(min_length=1, description="The commit of the rule asked.")
    complete: bool = Field(description="False for a draft.")
    scope: tuple[str, ...] = Field(description="The criterion labels in force.")
    head_text: str | None = Field(description="The exact contract text; None: none.")
    base_state: EnumFirstLookBase
    base_text: str | None = None

    @model_validator(mode="after")
    def _base_text_goes_with_read(self) -> Self:
        if (self.base_text is None) is (self.base_state is EnumFirstLookBase.READ):
            raise ValueError("base_text is given exactly when base_state is read")
        return self


class ModelFirstLookRecord(BaseModel):
    """One stored line: a first look, a second answer or a correction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invocation_id: str = Field(min_length=1)
    phase: EnumFirstLookPhase
    outcome: EnumFirstLookOutcome
    reason: str = ""
    at: str = Field(min_length=1, description="When, as ISO-8601 UTC.")
    ticket_id: str
    run_id: str
    assignment_revision: str
    rule_commit: str
    base_state: EnumFirstLookBase
    base_sha256: str | None = None
    head_sha256: str | None = None
    scope: tuple[str, ...] = ()
    scope_sha256: str
    judged: tuple[ModelBindsEntryAnswer, ...] = ()
    first_invocation_id: str | None = Field(
        default=None, description="The first look a later line answers or corrects."
    )


class ModelFirstLookJudgement(BaseModel):
    """What the compute step is given: the call, the stored lines and what asking the rule gave."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    call: ModelFirstLookCall
    invocation_id: str
    at: str
    judged: tuple[ModelBindsEntryAnswer, ...] | None = Field(
        default=None, description="The rule's entries; None when it was not asked."
    )
    fault: str | None = Field(default=None, description="The observer's own failure.")
    first: ModelFirstLookRecord | None = Field(
        default=None, description="The stored first look of this revision."
    )
    later: tuple[ModelFirstLookRecord, ...] = ()


class ModelFirstLookDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    record: ModelFirstLookRecord
    step: EnumFirstLookStep


class ModelFirstLookRecords(BaseModel):
    """Every stored line, to be counted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    records: tuple[ModelFirstLookRecord, ...] = ()


class ModelFirstLookCount(BaseModel):
    """Catches, over every first look as the denominator."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    first_looks: int
    not_judged: int
    without_second_answer: int
    catches: int
