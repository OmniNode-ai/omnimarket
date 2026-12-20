# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One instruction to forward, and the result of one pass."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCollaboratorInstruction(BaseModel):
    """The message handed to the channel: the ledger row's id, the collaborator and the instruction text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    instruction_id: str = Field(min_length=1)
    collaborator: str = Field(min_length=1)
    channel: str = Field(min_length=1)
    text: str


class ModelForwardPass(BaseModel):
    """How one pass went: the ids it sent, the ids it could not send, and the ledger rows it could not write."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sent: tuple[str, ...] = ()
    send_failed: tuple[str, ...] = ()
    row_failed: tuple[str, ...] = ()
    read_error: str | None = None

    @property
    def failed(self) -> bool:
        return bool(self.send_failed or self.row_failed or self.read_error)

    @property
    def detail(self) -> str:
        if self.read_error:
            return f"ledger read failed: {self.read_error}"
        text = f"sent={len(self.sent)} send_failed={len(self.send_failed)} row_failed={len(self.row_failed)}"
        if self.send_failed:
            text += f"; not sent: {','.join(self.send_failed)}"
        if self.row_failed:
            text += f"; sent but no ledger row: {','.join(self.row_failed)}"
        return text
