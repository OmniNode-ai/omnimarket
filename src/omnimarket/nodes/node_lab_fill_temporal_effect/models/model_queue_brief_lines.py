# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A queue line's brief as the door reads its declaring lines, and what it refuses them for."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

#: The pull request a brief says it continues.
CONTINUES_PR = re.compile(r"continues-pr=([\w.-]+#\d+)")
#: A line that declares the site a job edits or creates.
SITE_LINE = re.compile(
    r"^[ \t]*(?P<kind>fix-site|creates):[ \t]*`?(?P<repo>[^@\s`]+)@(?P<base>[^:\s`]+):(?P<path>[^\s`]+)`?[ \t]*$",
    re.MULTILINE,
)


class ModelQueueBriefLinesRequest(BaseModel):
    """The brief, its own words, the line's pr cell and whether the brief declares a read-only lane."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    brief: str
    #: The brief without its fenced examples and quoted ticket text.
    own: str
    pr: str
    read_only: bool = False


class ModelQueueBriefLinesResult(BaseModel):
    """Every refusal of the brief's declaring lines; empty when the line may be sent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    refusals: tuple[str, ...] = Field(default=())
