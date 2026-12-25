# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the ledger-rows citation read used by file retention."""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, ConfigDict


class ModelRetentionLedgerRowsRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reader: str
    files: tuple[str, ...]
    now: dt.datetime


class ModelRetentionLedgerRowsResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cited_names: frozenset[str] = frozenset()
    error: str = ""
