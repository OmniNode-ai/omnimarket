# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""How claim grounding reads a list of facts about one pull request or ticket.

OMN-21367. A worker's brief names its pull request and head on one line and
writes what failed on the lines below ("ci=RED", "Cause: ..."). Read row by row,
those lines belonged to nothing, so a true "failed" about the pull request was
refused on every rung. This is the parsed form of ``claim_grounding.fact_list``.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _same_thing(left: str, right: str) -> bool:
    """``repo#7`` and ``#7`` name one thing; ``repo#7`` and ``other#7`` do not."""
    repo_l, mark_l, number_l = left.lower().rpartition("#")
    repo_r, mark_r, number_r = right.lower().rpartition("#")
    if mark_l != mark_r or number_l != number_r:
        return False
    return repo_l == repo_r or not repo_l or not repo_r


class ModelClaimFactList(BaseModel):
    """Contract-declared rule for the rows below the line that names a thing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subject_pattern: str = Field(
        ...,
        min_length=1,
        description=(
            "Python re pattern of a ticket or pull request. The first match of a "
            "row is the row's subject; a row that names another one starts its own."
        ),
    )
    version_pattern: str = Field(
        ...,
        min_length=1,
        description=(
            "Python re pattern of a commit. One written on the subject's own row "
            "stands for the subject; one on a later row does not."
        ),
    )
    state_groups: tuple[str, ...] = Field(
        ...,
        min_length=1,
        description=(
            "The state groups the rows below may support. ``completed`` stays out: "
            "'5047 passed' in a cause line does not make the pull request merged."
        ),
    )

    @field_validator("subject_pattern", "version_pattern")
    @classmethod
    def _pattern_compiles(cls, pattern: str) -> str:
        re.compile(pattern)
        return pattern

    def rows_about(self, source: str, anchors: list[str], group: str) -> str:
        """The rows that continue a row whose subject, or its commit, is claimed.

        A blank line ends the list, and so does a row that names another ticket
        or pull request anywhere in it. A thing a row mentions after its subject
        gets no rows: the state below is not known to be about it.
        """
        if group not in self.state_groups:
            return ""
        rows: list[str] = []
        subject: str | None = None
        claimed = False
        for row in source.splitlines():
            named = [m.group(0) for m in re.finditer(self.subject_pattern, row)]
            if not row.strip():
                subject = None
            elif named and not (
                subject and all(_same_thing(subject, name) for name in named)
            ):
                subject = named[0]
                commits = {m.group(0) for m in re.finditer(self.version_pattern, row)}
                claimed = any(_same_thing(subject, a) or a in commits for a in anchors)
            elif subject and claimed:
                rows.append(row)
        return "\n".join(rows)


__all__: list[str] = ["ModelClaimFactList"]
