# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's reading of a ticket's requirements, as a typed report (OMN-28564).

Shared because the closer node produces it and ticket creation carries it in its result.
The report refuses nothing.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

REQUIREMENT_REPORT_VERSION = "1.0.0"


class EnumRequirementReportStatus(StrEnum):
    REPORTED = "reported"
    EMPTY_TEXT = "empty_text"
    NO_REQUIREMENTS = "no_requirements"
    READER_UNAVAILABLE = "reader_unavailable"


class ModelRequirementReportRequest(BaseModel):
    """A ticket text to read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_text: str


class ModelRequirementEntry(BaseModel):
    """One requirement label of the ticket."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(description="The label as the ticket writes it.")
    requirement: str = Field(description="The label as the closer names it.")
    falsifier_class: str = Field(
        description="The closer's falsifier kind, or unread when it reads no line for the label."
    )
    holds: tuple[str, ...] = Field(default=(), description="doubled, malformed.")
    readable: bool
    reason: str = Field(default="", description="Why the closer cannot read it.")
    passing_forms: tuple[str, ...] = Field(
        default=(), description="Line forms the closer reads; empty when readable."
    )


class ModelRequirementCount(BaseModel):
    """A count beside the number of requirements it was taken from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    count: int = Field(ge=0)
    of: int = Field(ge=0)


class ModelRequirementCounts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    doubled: ModelRequirementCount
    skipped: ModelRequirementCount
    malformed: ModelRequirementCount
    unreadable: ModelRequirementCount
    test_run: ModelRequirementCount
    lab_reading: ModelRequirementCount
    undetermined: ModelRequirementCount


class ModelRequirementReport(BaseModel):
    """What the closer reads in one ticket text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    report_version: str = REQUIREMENT_REPORT_VERSION
    status: EnumRequirementReportStatus
    requirement_count: int | None = Field(
        default=None, description="None when the reader was unavailable."
    )
    requirements: tuple[ModelRequirementEntry, ...] = ()
    skipped_labels: tuple[str, ...] = ()
    closer_holds: tuple[str, ...] = Field(
        default=(), description="The closer's own hold sentences."
    )
    counts: ModelRequirementCounts | None = None
    unavailable_reason: str = Field(
        default="", description="Exception type name when the reader was unavailable."
    )


__all__ = [
    "REQUIREMENT_REPORT_VERSION",
    "EnumRequirementReportStatus",
    "ModelRequirementCount",
    "ModelRequirementCounts",
    "ModelRequirementEntry",
    "ModelRequirementReport",
    "ModelRequirementReportRequest",
]
