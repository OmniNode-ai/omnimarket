# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the dod_evidence binds check (OMN-20032)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_binds_entry_answer import ModelBindsEntryAnswer

__all__ = ["ModelBindsCheckRequest", "ModelBindsCheckResult"]


class ModelBindsCheckRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    head_text: str  # the contract YAML as it stands now
    base_text: str | None = (
        None  # the same contract at the base ref; None for a new file
    )
    ticket_text: str | None = (
        None  # the live ticket's body as the caller read it; None when unread
    )


class ModelBindsCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    violations: tuple[str, ...] = ()
    judged: tuple[ModelBindsEntryAnswer, ...] = ()

    @property
    def clean(self) -> bool:
        return not self.violations
