# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab proof of one head, read together with its author.

One pure function answers, for one full head, whether the newest eligible lab line that names it records a pass.
What a lab line is and when it states a pass is ``model_lab_line_rule``.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.declared_write_logins import login_key
from omnimarket.models.model_lab_line_rule import load_lab_line_rule

_FULL_HEAD = re.compile(r"[0-9a-f]{40}", re.IGNORECASE)
_NAME = re.compile(r"\b[0-9a-f]{7,40}\b", re.IGNORECASE)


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
    eligible_texts: tuple[str, ...] = ()  # the body and comments that count
    other_passing_names: tuple[
        str, ...
    ] = ()  # commits of passing lines for other heads


def read_lab_proof(request: ModelLabProofRequest) -> ModelLabProofResult:
    if (
        _FULL_HEAD.fullmatch(request.head) is None
        or request.is_cross_repository is None
        or not login_key(request.author)
    ):
        return ModelLabProofResult(answer=EnumLabProofAnswer.UNREAD)

    author_key = login_key(request.author)
    allowed_keys = {login_key(login) for login in request.allowed_logins}
    allowed_keys.discard("")

    # (text, is_body, comment index in request.comments or None)
    eligible: list[tuple[str, bool, int | None]] = []
    if request.is_cross_repository is False:
        eligible.append((request.body, True, None))
        for index, comment in enumerate(request.comments):
            key = login_key(comment.author)
            if key and (key == author_key or key in allowed_keys):
                eligible.append((comment.body, False, index))

    rule = load_lab_line_rule()
    head_lower = request.head.lower()
    decided_passed: bool | None = None
    decided_in_body = False
    decided_by_comment: int | None = None
    has_other_named = False
    other_passing: set[str] = set()

    for text, is_body, comment_index in eligible:
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if re.match(rule.lab_start, line) is None:
                continue
            names = _NAME.findall(line)
            if not names:
                continue
            passed = rule.passes(rule.records(lines, i))
            if any(head_lower.startswith(name.lower()) for name in names):
                decided_passed = passed
                decided_in_body = is_body
                decided_by_comment = None if is_body else comment_index
            else:
                has_other_named = True
                if passed:
                    other_passing.update(names)

    if decided_passed is not None:
        answer = (
            EnumLabProofAnswer.NAMES_HEAD_AND_PASSED
            if decided_passed
            else EnumLabProofAnswer.NAMES_HEAD_NOT_PASSED
        )
    elif has_other_named:
        answer = EnumLabProofAnswer.NAMES_OTHER_HEAD
    else:
        answer = EnumLabProofAnswer.NONE

    return ModelLabProofResult(
        answer=answer,
        decided_in_body=decided_in_body,
        decided_by_comment=decided_by_comment,
        eligible_texts=tuple(text for text, _, _ in eligible),
        other_passing_names=tuple(sorted(other_passing)),
    )
