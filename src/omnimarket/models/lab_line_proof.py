# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The records of the lab proof of one head, read together with its author.

The function that answers is ``read_lab_proof`` in the landing proof gate's handler.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumLabProofAnswer(StrEnum):
    NAMES_HEAD_AND_PASSED = "names_head_and_passed"
    NAMES_HEAD_NOT_PASSED = "names_head_not_passed"
    NAMES_OTHER_HEAD = "names_other_head"
    NONE = "none"
    UNREAD = "unread"


class ModelLabProofComment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    author: str | None
    body: str


class ModelLabProofRequest(BaseModel):
    """One pull request's text; ``comments`` are oldest first."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head: str
    author: str | None
    is_cross_repository: bool | None
    body: str
    comments: tuple[ModelLabProofComment, ...] = ()
    allowed_logins: tuple[str, ...] = ()


class ModelLabProofResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: EnumLabProofAnswer
    decided_in_body: bool = False  # the deciding line stands in the body
    decided_by_comment: int | None = None  # or in the comment at this place
    refusing_clause: str = ""  # the clause that kept the deciding line from a pass
    eligible_texts: tuple[str, ...] = ()  # the body and comments that count
    other_passing_names: tuple[
        str, ...
    ] = ()  # commits of passing lines for other heads
