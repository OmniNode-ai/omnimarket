# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One disk alarm row to send, what became of it, and a row kept until the ledger answers (OMN-28171)."""

from __future__ import annotations

from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelDiskAlarmSendRequest(BaseModel):
    """The row of one fault as this run would write it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(min_length=1, description="The fault the row is about.")
    row: str = Field(min_length=1, description="The row built from this reading.")
    at: AwareDatetime
    state_file: Path = Field(
        description="The alarm state file; kept rows are written beside it."
    )


class ModelDiskAlarmSendResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    row: str = Field(
        description="The row that was sent: an earlier one while it is unconfirmed."
    )
    written: bool = Field(description="The ledger holds the row.")
    note: str = Field(default="", description="Why it does not, when it does not.")


class ModelDiskAlarmHeldRow(BaseModel):
    """A row sent and not yet answered, with the request id it is sent again under."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: str = Field(min_length=1)
    row: str = Field(min_length=1)
    tried_at: AwareDatetime
