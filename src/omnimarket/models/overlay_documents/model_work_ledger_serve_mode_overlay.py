# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the work ledger serve's write mode through (OMN-19609).

``append_mode`` says where the serve lands an accepted row: ``file`` (the file judge appends to the
ledger file, the default and the state with no record) or ``bus`` (the database alone, judged by the
reducer's guards). ``judge_window_hours`` is how far back the database judge reads rows for the guards
that read the ledger before a row (ids, hold surfaces, CLAIMs, rulings); the file judge read the live
file, which rolls at least daily. No value is a secret.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.models.work_ledger_append import EnumLedgerAppendMode


class ModelWorkLedgerServeModeOverlay(BaseModel):
    """The serve's write mode, as the settings store holds it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    append_mode: EnumLedgerAppendMode = EnumLedgerAppendMode.FILE
    judge_window_hours: int = Field(default=24, ge=1, le=24 * 14)

    @field_validator("append_mode")
    @classmethod
    def _a_resting_mode(cls, value: EnumLedgerAppendMode) -> EnumLedgerAppendMode:
        if value is EnumLedgerAppendMode.FENCED:
            raise ValueError(
                "fenced is the handover, not a mode to set; set file or bus"
            )
        return value


__all__: list[str] = ["ModelWorkLedgerServeModeOverlay"]
