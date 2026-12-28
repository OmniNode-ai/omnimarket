# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, result and stored observation of the uncertain delivery recovery."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

INVOCATION_PLACEHOLDER = "{invocation_id}"


class EnumRecoveryState(StrEnum):
    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"


class EnumRecoveryReason(StrEnum):
    COMPLETED = "completed"
    RECEIPT_INVALID = "receipt_invalid"
    RECEIPT_NOT_UNCERTAIN = "receipt_not_uncertain"
    RECEIPT_TOOL_MISMATCH = "receipt_tool_mismatch"
    REQUEST_IDENTITY_MISMATCH = "request_identity_mismatch"
    STATUS_UNREACHABLE = "status_unreachable"
    STATUS_HTTP_404 = "status_http_404"
    STATUS_HTTP_ERROR = "status_http_error"
    STATUS_INVALID_RESPONSE = "status_invalid_response"
    STATUS_NOT_COMPLETED = "status_not_completed"
    INVOCATION_ECHO_MISMATCH = "invocation_echo_mismatch"
    TOOL_ECHO_MISMATCH = "tool_echo_mismatch"
    IDEMPOTENCY_KEY_ECHO_MISMATCH = "idempotency_key_echo_mismatch"


class ModelUncertainDeliveryRecoveryRequest(BaseModel):
    """What the caller holds after a ``delivery_uncertain`` answer.

    It carries the identity of the original call and never its arguments, so
    this node has nothing to resend.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    signed_receipt: str = Field(
        min_length=1,
        description="The portable receipt JSON text, exactly as the gateway sent it.",
    )
    receipt_public_key_b64: str = Field(
        min_length=1,
        description="The gateway's trusted Ed25519 public key, raw bytes in base64.",
    )
    tool_name: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    status_url_template: str = Field(
        description="The gateway's read-only status URL with an {invocation_id} slot.",
    )

    state_dir: Path = Field(
        description="Where this caller keeps its receipts and observations.",
    )
    status_timeout_seconds: float = Field(gt=0)
    max_status_response_bytes: int = Field(gt=0)

    @field_validator("status_url_template")
    @classmethod
    def _check_template(cls, value: str) -> str:
        if not value.startswith(("https://", "http://")):
            raise ValueError("status_url_template must be an http or https URL")
        if INVOCATION_PLACEHOLDER not in value:
            raise ValueError("status_url_template must contain {invocation_id}")
        return value


class ModelRecoveryObservation(BaseModel):
    """A recovered result, stored beside the receipt and linked to it by digest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    receipt_sha256: str
    invocation_id: str
    tool_name: str
    idempotency_key: str
    result: dict[str, JsonValue]


class ModelUncertainDeliveryRecoveryResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    state: EnumRecoveryState
    reason: EnumRecoveryReason
    receipt_sha256: str
    invocation_id: str | None = None
    newly_resolved: bool = False
    status_reads: int = 0
    result: dict[str, JsonValue] | None = None
