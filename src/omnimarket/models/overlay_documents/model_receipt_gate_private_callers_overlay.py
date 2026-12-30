# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The private callers of the receipt gate, held in the settings store (OMN-28193).

A public repository names no private one, so the callers it must not name are a
setting with the same shape as a caller in the pin policy.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_receipt_gate_pin_advance import ModelPinCaller


class ModelReceiptGatePrivateCallersOverlay(BaseModel):
    """``private_callers``: caller pin-site declarations added to the contract's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    private_callers: tuple[ModelPinCaller, ...] = ()
