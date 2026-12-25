# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the customer-key readiness check (c29), read from the settings store (OMN-27955).

The check sends one delegation with the organisation's own provider key, which costs real money. Before that model call it
reads ``monthly_spend_limit_usd``, adds up what its own receipts of the calendar month cost, and refuses when the limit is
reached or cannot be read. The number lives only in the store (no contract default, no file). The key is optional in the
document so the first set creates the record; the check refuses while it is absent and names the setting.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

C29_CUSTOMER_BYO_KEY_CHECK_OVERLAY_ID = "c29_customer_byo_key_check"


class ModelC29CustomerByoKeyCheckOverlay(BaseModel):
    """The check's monthly spend limit in US dollars."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    monthly_spend_limit_usd: float | None = Field(default=None, gt=0, strict=True)


__all__ = [
    "C29_CUSTOMER_BYO_KEY_CHECK_OVERLAY_ID",
    "ModelC29CustomerByoKeyCheckOverlay",
]
