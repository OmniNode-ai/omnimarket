# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a reader of the landing proof gate is asked and hands back, shared across nodes."""

import re

from pydantic import BaseModel, ConfigDict

from omnimarket.models.lab_line_proof import ModelLabProofComment

ROW_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z) \| ([A-Z-]+) \|(.*)$"
)
NOTICE_TYPES = frozenset({"HOLD", "MSG", "RULING", "OPERATOR-CONSENT"})


class ModelProofText(BaseModel):
    """What the proof reader read of one pull request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    author: str | None
    is_cross_repository: bool | None
    body: str
    comments: tuple[ModelLabProofComment, ...] = ()  # oldest first
    files: tuple[str, ...] = ()


class ModelLedgerNotice(BaseModel):
    """An open HOLD row or do-not-land message naming the pull request, not lifted by a RELEASE."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    rtype: str
    ts: str


class ModelProofGateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    number: int
    base: str
    head: str
    # False when the caller has no ledger to give (a hosted workflow); the result then says the ledger was not checked
    check_ledger: bool = True
