# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pin policy as loaded for one run (OMN-28193)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_receipt_gate_pin_advance import ModelReceiptGatePinPolicy


class ModelLoadedPinPolicy(BaseModel):
    """The contract's callers plus the stored ones, and why none were stored."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy: ModelReceiptGatePinPolicy
    private_callers_note: str = ""
