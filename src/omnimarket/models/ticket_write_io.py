# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed ticket bus commands and terminal results (OMN-20595)."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)

_LOG = logging.getLogger(__name__)
_LOG_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


def log_token(value: object) -> str:
    """A caller's value as one log field: ``-`` when absent, ``invalid`` when not a plain token."""
    if value is None or value == "":
        return "-"
    text = str(value)
    return text if _LOG_TOKEN.fullmatch(text) else "invalid"


class ModelTicketWriteRequest(ModelCreateTicketRequest):
    """The guarded operation plus the same caller/replay identity as SCM."""

    correlation_id: UUID
    idempotency_key: str = Field(min_length=1, max_length=256)
    requested_by_lane: str = Field(
        min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"
    )
    requested_by_run: str | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="before")
    @classmethod
    def _say_no_asker(cls, data: object) -> object:
        """Log a command that names no asker; the required field still refuses it (OMN-27938)."""
        if isinstance(data, Mapping) and not data.get("requested_by_lane"):
            _LOG.warning(
                "ticket request: asker=not-named operation=%s ticket=%s refused",
                log_token(data.get("operation")),
                log_token(data.get("ticket_id")),
            )
        return data

    def ticket_request(self) -> ModelCreateTicketRequest:
        return ModelCreateTicketRequest.model_validate(
            {
                field: getattr(self, field)
                for field in ModelCreateTicketRequest.model_fields
            }
        )


class _TicketTerminal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    operation: EnumTicketOperation
    idempotency_key: str
    requested_by_lane: str
    requested_by_run: str | None = None


class ModelTicketWriteCompleted(_TicketTerminal):
    outcome: Literal["completed"] = "completed"
    replayed: bool = False
    result: ModelCreateTicketResult


class ModelTicketWriteFailed(_TicketTerminal):
    outcome: Literal["failed"] = "failed"
    reason: str
    terminal_failure_cause: str
    finding_codes: list[str] = Field(default_factory=list)
    retry_at: AwareDatetime | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="rate_limited: the UTC time Linear's allowance returns (OMN-27938).",
    )


class ModelTicketContractWritten(BaseModel):
    """Checked Linear readback. Consumers deduplicate on the payload's event_id."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: UUID
    draft_id: UUID
    ticket_id: str = Field(min_length=1)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{16}$")
    content_sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        description="SHA256 of the UTF-8 compact JSON array [title, description].",
    )
    updated_at: str = Field(min_length=1, description="Linear's unmodified updatedAt.")
