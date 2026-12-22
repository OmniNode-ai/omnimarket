# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One accepted ledger row in, one PR-open outcome out (OMN-27013)."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumLanePrOpenOutcome(StrEnum):
    OPENED = "opened"
    ALREADY_OPEN = "already_open"
    FAILED = "failed"
    REFUSED = "refused"
    NOT_NEEDS_PR_OPEN = "not_needs_pr_open"


class ModelLanePrOpenRequest(BaseModel):
    """The accepted-row event: the exact ledger row as ``raw_row``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    raw_row: str


class ModelLanePrOpenResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumLanePrOpenOutcome
    repo: str = ""
    branch: str = ""
    detail: str = ""


class ModelLanePrOpenPassBudget(BaseModel):
    """The contract's ``pass_budget``: how long one tick pass may work, in seconds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    budget_s: float = Field(gt=0)
    request_reserve_s: float = Field(gt=0)
    scm_call_timeout_s: float = Field(gt=0)
    append_timeout_s: int = Field(gt=0)


class ModelScmCall(BaseModel):
    """One ``onex scm`` call of a pass and its wall time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verb: str
    repo: str
    wall_s: float
    outcome: str


class ModelLanePrOpenReceipt(BaseModel):
    """What one tick pass did, written as ``last-run.json`` in its state directory."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ran_at: str
    budget_s: float
    elapsed_s: float
    requests_handled: int
    requests_deferred: int
    opened: int
    skipped: int
    failed: int
    scm_calls: tuple[ModelScmCall, ...] = ()
