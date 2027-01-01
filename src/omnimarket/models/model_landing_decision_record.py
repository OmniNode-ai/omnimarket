# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one landing decision withheld, and the holds it read (OMN-28628)."""

from __future__ import annotations

from pydantic import Field

from omnimarket.models.model_landing_holds import ModelLandingHolds


class ModelLandingDecisionRecord(ModelLandingHolds):
    """Base of the record of one decision: the stop, if any, beside the holds read."""

    withheld_reason: str | None = Field(
        default=None,
        description=(
            "Why a head was not armed or written: '<code>: <detail>' (ledger_holds_unknown, grant_required, "
            "lab_pass_*, goal_held, goal_unknown), or for a refused write the EnumPrLandingWithheldReason code, "
            "with ``: <EnumPrLandingRefusalDetail>`` when one applies."
        ),
    )


__all__: list[str] = ["ModelLandingDecisionRecord"]
