# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's ``config.hook_emit_drain`` section, typed."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelHookRecordClass(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    event_types: tuple[str, ...]
    priority: int
    sink: Literal["ledger_append", "event_emit"]


class ModelHookLedgerAppendPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    kind: str
    row_template: str
    row_cap_chars: int = Field(gt=0)
    requested_by_lane: str
    requesting_host: str
    text_field: str = "prompt_preview"
    session_field: str = "session_id"


class ModelHookDrainPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    record_classes: tuple[ModelHookRecordClass, ...]
    backoff_seconds: float = Field(default=30.0, ge=0)
    quarantine_after_failures: int = Field(default=5, ge=1)
    quarantine_requires_peer_publish: bool = True
    batch_limit: int = Field(default=200, ge=1)
    ledger_append: ModelHookLedgerAppendPolicy
