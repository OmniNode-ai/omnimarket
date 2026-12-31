# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One lookup in the settings record an install ships."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLimitsRecordRequest(BaseModel):
    """The record to look up, named as the settings store names it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    record: str


class ModelLimitsRecordResult(BaseModel):
    """The shipped values of a record, or ``None`` when the install ships none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    values: dict[str, object] | None
