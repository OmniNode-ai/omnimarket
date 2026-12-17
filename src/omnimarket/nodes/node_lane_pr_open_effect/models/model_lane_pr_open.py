# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One accepted ledger row in, one PR-open outcome out (OMN-27013)."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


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
