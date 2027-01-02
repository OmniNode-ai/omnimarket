# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The experiment records held in the settings store overlay ``experiment_records`` (OMN-28968).

One entry per experiment under ``record.<name>``. An entry carries its own ``revision`` and the history of its
shares; the set node refuses a write that does not raise the revision by one or that rewrites the history. A record
has no field that could name a check, a permission or a safety rule, and a variant names one identifier that the
consumer must itself approve.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

ExperimentName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
#: One identifier: an approved operation or a delegation routing entry, never free workflow text.
Reference = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
]

SHARE_WHOLE = 100


class EnumExperimentState(StrEnum):
    ON = "on"
    PAUSED = "paused"
    OFF = "off"


class EnumSubjectKind(StrEnum):
    TICKET = "ticket"
    SESSION = "session"
    REQUEST = "request"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelExperimentVariant(_Frozen):
    name: ExperimentName
    share: int = Field(ge=0, le=SHARE_WHOLE, strict=True)
    operation: Reference | None = None
    routing_entry: Reference | None = None

    @model_validator(mode="after")
    def _one_reference(self) -> ModelExperimentVariant:
        if (self.operation is None) == (self.routing_entry is None):
            raise ValueError(
                f"variant {self.name}: name exactly one of operation or routing_entry"
            )
        return self


class ModelExperimentShares(_Frozen):
    """The shares in force from one revision on."""

    revision: int = Field(ge=1, strict=True)
    in_force_from: AwareDatetime
    shares: dict[ExperimentName, int]


class ModelExperimentSettingsRecord(_Frozen):
    question: str = Field(min_length=1)
    changes: str = Field(min_length=1)
    variants: tuple[ModelExperimentVariant, ...] = Field(min_length=1)
    subject_kind: EnumSubjectKind
    # The work classes the experiment applies to; empty: every work of the subject kind.
    scopes: tuple[str, ...] = ()
    state: EnumExperimentState
    owner: str = Field(min_length=1)
    start: AwareDatetime
    end: AwareDatetime
    measure: str = Field(min_length=1)
    stop_rule: str = Field(min_length=1)
    revision: int = Field(ge=1, strict=True)
    share_history: tuple[ModelExperimentShares, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _whole(self) -> ModelExperimentSettingsRecord:
        names = [variant.name for variant in self.variants]
        if len(set(names)) != len(names):
            raise ValueError("variant names repeat")
        total = sum(variant.share for variant in self.variants)
        if total != SHARE_WHOLE:
            raise ValueError(f"the shares add to {total}, not {SHARE_WHOLE}")
        if self.end <= self.start:
            raise ValueError("the end date is not after the start")
        revisions = [entry.revision for entry in self.share_history]
        times = [entry.in_force_from for entry in self.share_history]
        if revisions != sorted(set(revisions)) or times != sorted(times):
            raise ValueError("the share history is not in order")
        if revisions[-1] > self.revision:
            raise ValueError(
                "the share history names a revision the record has not reached"
            )
        if self.share_history[-1].shares != {v.name: v.share for v in self.variants}:
            raise ValueError(
                "the newest share history entry is not the variants' shares"
            )
        return self


class ModelExperimentsDocument(_Frozen):
    record: dict[ExperimentName, ModelExperimentSettingsRecord] = Field(
        default_factory=dict
    )
