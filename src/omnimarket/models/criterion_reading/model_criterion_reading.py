# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One lab reading of one ticket requirement, as a second worker records it (OMN-28327).

The reading answers an "integrated:" requirement in the sprint closer. It names the text it read by hash, the
revisions it read and one line from a run. ``reader_started_at`` is the time of the first row the reader's lane has
in the work record, read there by the storing side: a worker that started after a merge cannot have written it. A
met reading names its run as ``ModelIntegrationReading`` does for a running change.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Cells that name nothing: a met reading carrying only these has not shown
# its run.
_RUNNING_CELL_FILLERS = frozenset({"none", "n/a", "na", "tbd", "-", "x", "unknown"})

_RUNNING_CELLS_REQUIRED = (
    "a met reading names the entry point that runs the check (running_path) and one line from its "
    "latest run (running_line); a revision hash, a command echo or one ready answer is not a reading"
)


class ReadingShapeError(ValueError):
    """A reading that breaks its own rules; ``field`` names where, ``incomplete`` whether something is missing."""

    def __init__(self, field: str, message: str, *, incomplete: bool = False) -> None:
        super().__init__(message)
        self.field = field
        self.incomplete = incomplete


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
            raise ReadingShapeError(
                "expected.value",
                "value names what the line shows; it is not blank",
                incomplete=True,
            )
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

    @model_validator(mode="after")
    def _shape(self) -> ModelCriterionReading:
        for name, value in (
            ("read_at", self.read_at),
            ("reader_started_at", self.reader_started_at),
        ):
            if value.tzinfo is None:
                raise ReadingShapeError(
                    name, f"{name} carries its time zone; a bare time cannot be aged"
                )
        if self.reader_started_at > self.read_at:
            raise ReadingShapeError(
                "read_at", "the reader started no later than it read"
            )
        for name in ("command", "reader_lane", "reader_run"):
            if not getattr(self, name).strip():
                raise ReadingShapeError(
                    name,
                    f"{name} is not blank; it names a concrete thing",
                    incomplete=True,
                )
        repositories = [revision.repository for revision in self.revisions]
        if len(set(repositories)) != len(repositories):
            raise ReadingShapeError(
                "revisions", "one revision per repository; a repository is named once"
            )
        if self.verdict is EnumReadingVerdict.MET:
            running_path = self.running_path.strip()
            running_line = self.running_line.strip()
            if (
                not running_path
                or len(running_path.split()) != 1
                or running_path.lower() in _RUNNING_CELL_FILLERS
            ):
                raise ReadingShapeError(
                    "running_path", _RUNNING_CELLS_REQUIRED, incomplete=True
                )
            if (
                not running_line
                or running_line.lower() in _RUNNING_CELL_FILLERS
                or running_line.lower() == running_path.lower()
            ):
                raise ReadingShapeError(
                    "running_line", _RUNNING_CELLS_REQUIRED, incomplete=True
                )
            if not self.expected.satisfied_by(self.running_line):
                raise ReadingShapeError(
                    "running_line",
                    "a met reading's running_line satisfies expected "
                    f"({self.expected.comparison.value} {self.expected.value.strip()!r})",
                )
        return self


__all__ = [
    "EnumReadingComparison",
    "EnumReadingVerdict",
    "ModelCriterionReading",
    "ModelReadingExpectation",
    "ModelReadingRevision",
    "ReadingShapeError",
]
