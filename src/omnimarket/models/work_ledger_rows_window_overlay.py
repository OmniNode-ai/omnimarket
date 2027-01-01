# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared overlay model of the work ledger rows window, read by the query node and its settings node."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRowsWindowOverlay(BaseModel):
    """The deployment fact of the bounded rows window; no key has a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    default_rows_window_days: int = Field(ge=1)
    # The default count cap of a rows read; absent means the contract's rows_default_limit.
    default_rows_limit: int | None = Field(default=None, ge=1)
    # The held rows window (OMN-24031): optional, read by work_ledger_rows_window_cache; absent
    # means the contract's work_ledger_query.rows_window_cache values.
    rows_window_cache_ttl_seconds: int | None = Field(default=None, ge=1)
    rows_window_cache_max_windows: int | None = Field(default=None, ge=1)
    rows_window_cache_max_read_windows: int | None = Field(default=None, ge=1)
    # The longest window a read may ask for (OMN-26609); absent means the contract's rows_max_window_days.
    max_rows_window_days: int | None = Field(default=None, ge=1)
