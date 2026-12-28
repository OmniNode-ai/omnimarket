# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and result of ``score_judgements``: did lab models judge that a test shows a requirement."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumJudgementLabel(StrEnum):
    YES = "yes"
    NO = "no"


class EnumJudgementRowKind(StrEnum):
    """``natural`` is a pair a second worker refused, ``built`` pairs a test with another requirement."""

    SIGNED = "signed"
    NATURAL = "natural"
    BUILT = "built"


class EnumJudgementAnswer(StrEnum):
    YES = "yes"
    NO = "no"
    CANNOT_TELL = "cannot_tell"


class EnumJudgementVerdict(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    NO_RESULT = "no_result"


class EnumJudgementNoVote(StrEnum):
    """Why a call, or the lack of one, casts no vote; a failed call is counted by its own cause."""

    OTHER_BACKEND_REQUESTED = "other_backend_requested"
    OTHER_BACKEND_ANSWERED = "other_backend_answered"
    OTHER_SERVED_MODEL = "other_served_model"
    PIN_NOT_HONOURED = "pin_not_honoured"
    FAILED_WITHOUT_CAUSE = "failed_without_cause"
    UNREADABLE = "unreadable"
    MISSING = "missing"
    SAME_SERVED_MODEL = "same_served_model"


class ModelJudgementRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    label: EnumJudgementLabel
    kind: EnumJudgementRowKind
    test_code: str


class ModelJudgementCall(BaseModel):
    """One call's record. ``arm`` is the backend id of the arm the call was made for."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    row_id: str = Field(min_length=1)
    arm: str = Field(min_length=1)
    requested_backend: str | None = None
    answering_backend: str | None = None
    pin_honoured: bool | None = None
    served_model: str | None = None
    seconds: float | None = Field(default=None, ge=0)
    exit_code: int | None = None
    failure_cause: str | None = Field(default=None, pattern=r"^[a-z0-9_]+$")
    answer: EnumJudgementAnswer | None = None
    line: str | None = None


class ModelJudgementArm(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: str = Field(min_length=1)
    served_model: str = Field(min_length=1)


class ModelJudgementPair(BaseModel):
    """Two backends that must both say yes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    first: str = Field(min_length=1)
    second: str = Field(min_length=1)


class ModelJudgementArms(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backends: tuple[ModelJudgementArm, ...] = Field(min_length=1)
    pairs: tuple[ModelJudgementPair, ...] = ()


class ModelJudgementCauseCount(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cause: str
    count: int = Field(ge=1)


class ModelJudgementArmScore(BaseModel):
    """One single backend, or one pair (``backends`` then names both)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backends: tuple[str, ...]
    verdict: EnumJudgementVerdict
    rows: int
    wrong_rows: int
    wrong_accepted: int
    wrong_accept_upper_bound: float
    wrong_accepted_signed: int
    wrong_accepted_natural: int
    wrong_accepted_built: int
    right_rows: int
    right_not_accepted: int
    cannot_tell: int
    yes_line_not_found: int
    rows_without_vote: int
    no_vote_share: float
    no_vote_by_cause: tuple[ModelJudgementCauseCount, ...]
    repeats: int
    rows_without_record: tuple[str, ...]
    median_seconds: float | None
    slowest_tenth_seconds: float | None


class ModelJudgementScore(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    arms: tuple[ModelJudgementArmScore, ...]
    pairs: tuple[ModelJudgementArmScore, ...]
