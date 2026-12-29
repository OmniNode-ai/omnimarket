# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One lab reading of one ticket requirement, as a second worker records it (OMN-28327).

The reading answers an "integrated:" requirement in the sprint closer. It names the text it read by hash, the
revisions it read and one line from a run. ``reader_started_at`` is the time of the first row the reader's lane has
in the work record, read there by the storing side: a worker that started after a merge cannot have written it. A
met reading names its run as ``ModelIntegrationReading`` does for a running change.

A met reading also carries the command and the line of a control that failed the same expectation. Without one it is
kept as ``could_not_read`` with a ``refusal``, so no consumer of this record can count it as met. A met reading
carrying only one half of its control is likewise kept as ``could_not_read`` with a ``refusal`` and neither half.
"""

from __future__ import annotations

import json
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Cells that name nothing: a met reading carrying only these has not shown
# its run.
_RUNNING_CELL_FILLERS = frozenset({"none", "n/a", "na", "tbd", "-", "x", "unknown"})

_RUNNING_CELLS_REQUIRED = (
    "a met reading names the entry point that runs the check (running_path) and one line from its "
    "latest run (running_line); a revision hash, a command echo or one ready answer is not a reading"
)


#: Why a reading that said met is kept as a refusal.
REFUSAL_CONTROL_MISSING = "control_missing"
REFUSAL_CONTROL_DID_NOT_FAIL = "control_did_not_fail"
REFUSAL_CONTROL_HALF_MISSING = "control_half_missing"


def control_cell(value: object) -> object:
    """A blank cell or a word that names nothing is no control."""
    if isinstance(value, str) and value.strip().lower() in {""} | _RUNNING_CELL_FILLERS:
        return None
    return value


class EnumReadingVerdict(StrEnum):
    """What the reader concluded about the requirement."""

    MET = "met"
    NOT_MET = "not_met"
    COULD_NOT_READ = "could_not_read"


class EnumReadingComparison(StrEnum):
    """How a run line is matched against the expected value."""

    CONTAINS = "contains"
    ABSENT = "absent"
    EQUALS = "equals"


class _Frozen(BaseModel):
    """A record, not a workbench: built once, never mutated."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelReadingExpectation(_Frozen):
    """What one line of the run must (or must not) show."""

    comparison: EnumReadingComparison
    value: str = Field(min_length=1)

    def satisfied_by(self, line: str) -> bool:
        """Whether one line of the run shows the expected value.

        Case-sensitive; surrounding blanks of both sides are ignored.
        """
        needle = self.value.strip()
        seen = line.strip()
        if self.comparison is EnumReadingComparison.CONTAINS:
            return needle in seen
        if self.comparison is EnumReadingComparison.ABSENT:
            return needle not in seen
        return seen == needle

    @model_validator(mode="after")
    def _value_names_a_thing(self) -> ModelReadingExpectation:
        if not self.value.strip():
            raise ValueError("value names what the line shows; it is not blank")
        return self


class ModelReadingRevision(_Frozen):
    """One repository, pinned at the commit that was read."""

    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class ModelCriterionReading(_Frozen):
    """One lab reading of one ticket requirement."""

    # The requirement read: its ticket, its criterion label and the hash of the
    # criterion text as it stood when read.
    ticket_id: str = Field(pattern=r"^OMN-[0-9]+$")
    label: str = Field(pattern=r"^AC[0-9]+$")
    criterion_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    verdict: EnumReadingVerdict
    # What was read: one revision per repository.
    revisions: tuple[ModelReadingRevision, ...] = Field(min_length=1)
    # The entry point that executes the check: unit, node, route or tick step.
    running_path: str = ""
    # One line from that entry point's latest run showing the criterion.
    running_line: str = ""
    # The command whose run the line came from.
    command: str = Field(min_length=1)
    expected: ModelReadingExpectation
    read_at: datetime
    # Who read it: the lane and its run.
    reader_lane: str = Field(min_length=1)
    reader_run: str = Field(min_length=1)
    # The first row the reader's lane has in the work record; never taken from the request.
    reader_started_at: datetime
    # evidence_id of the contract's check the reading judged; empty for a reading of a running system.
    bound_check: str = ""
    # The command and the line of a control that failed the same expectation; both or neither.
    control_command: str | None = None
    control_line: str | None = None
    # Why a reading that said met is kept as could_not_read.
    refusal: str | None = None
    # The first other payload that came under the same key; set by the store only.
    contradicted_by: dict[str, Any] | None = None

    @field_validator("control_command", "control_line", mode="before")
    @classmethod
    def _no_control(cls, value: object) -> object:
        return control_cell(value)

    @field_validator("contradicted_by", mode="before")
    @classmethod
    def _decoded(cls, value: object) -> object:
        return json.loads(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _shape(self) -> ModelCriterionReading:
        for name, value in (
            ("read_at", self.read_at),
            ("reader_started_at", self.reader_started_at),
        ):
            if value.tzinfo is None:
                raise ValueError(
                    f"{name} carries its time zone; a bare time cannot be aged"
                )
        if self.reader_started_at > self.read_at:
            raise ValueError("the reader started no later than it read")
        for name in ("command", "reader_lane", "reader_run"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} is not blank; it names a concrete thing")
        repositories = [revision.repository for revision in self.revisions]
        if len(set(repositories)) != len(repositories):
            raise ValueError("one revision per repository; a repository is named once")
        if self.verdict is EnumReadingVerdict.MET:
            running_path = self.running_path.strip()
            running_line = self.running_line.strip()
            if (
                not running_path
                or len(running_path.split()) != 1
                or running_path.lower() in _RUNNING_CELL_FILLERS
            ):
                raise ValueError(_RUNNING_CELLS_REQUIRED)
            if (
                not running_line
                or running_line.lower() in _RUNNING_CELL_FILLERS
                or running_line.lower() == running_path.lower()
            ):
                raise ValueError(_RUNNING_CELLS_REQUIRED)
            if not self.expected.satisfied_by(self.running_line):
                raise ValueError(
                    "a met reading's running_line satisfies expected "
                    f"({self.expected.comparison.value} {self.expected.value.strip()!r})"
                )
        return self

    @model_validator(mode="after")
    def _met_needs_a_failed_control(self) -> ModelCriterionReading:
        """A met without a control that failed is kept, as a refusal: never dropped, never met."""
        if (self.control_command is None) != (self.control_line is None):
            if self.verdict is not EnumReadingVerdict.MET:
                raise ValueError("a control has both halves: its command and its line")
            object.__setattr__(self, "verdict", EnumReadingVerdict.COULD_NOT_READ)
            object.__setattr__(self, "refusal", REFUSAL_CONTROL_HALF_MISSING)
            object.__setattr__(self, "control_command", None)
            object.__setattr__(self, "control_line", None)
            return self
        if self.refusal is not None and (
            not self.refusal.strip() or self.verdict is EnumReadingVerdict.MET
        ):
            raise ValueError("a refusal says why and never stands on a met reading")
        if self.verdict is not EnumReadingVerdict.MET:
            return self
        if self.control_line is None:
            refusal = REFUSAL_CONTROL_MISSING
        elif self.expected.satisfied_by(self.control_line):
            refusal = REFUSAL_CONTROL_DID_NOT_FAIL
        else:
            return self
        object.__setattr__(self, "verdict", EnumReadingVerdict.COULD_NOT_READ)
        object.__setattr__(self, "refusal", refusal)
        return self


__all__ = [
    "REFUSAL_CONTROL_DID_NOT_FAIL",
    "REFUSAL_CONTROL_HALF_MISSING",
    "REFUSAL_CONTROL_MISSING",
    "EnumReadingComparison",
    "EnumReadingVerdict",
    "ModelCriterionReading",
    "ModelReadingExpectation",
    "ModelReadingRevision",
]
