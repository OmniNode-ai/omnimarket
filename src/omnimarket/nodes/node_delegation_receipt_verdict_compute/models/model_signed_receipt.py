# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegation receipt signed by the runtime that ran it and chained to the receipt before it."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_delegation_receipt_verdict_compute.models.model_receipt_verdict_request import (
    ModelDelegationReceipt,
)

GENESIS_PREVIOUS_HASH = "0" * 64


class ModelSignedDelegationReceipt(BaseModel):
    """One link: the receipt, who signed it, its parent run and the hash of the previous link."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    receipt: ModelDelegationReceipt
    runtime_id: str = Field(min_length=1)
    parent_run_id: UUID
    sequence: int = Field(ge=0)
    previous_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    receipt_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    key_id: str = Field(min_length=1)
    signature: str = Field(
        min_length=1, description="Base64 Ed25519 over receipt_hash."
    )


class ModelReceiptChainExport(BaseModel):
    """A tenant's chain with the public key to check it; nothing else is needed to verify."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    public_key: str = Field(min_length=1, description="Base64 Ed25519 public key.")
    links: tuple[ModelSignedDelegationReceipt, ...]


class ModelChainVerdict(BaseModel):
    """Whether a chain verifies and, when not, the first link that broke it."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    valid: bool
    reason: str
    broken_at: int | None = None
