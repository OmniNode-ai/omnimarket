# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The holds a landing record names as read and without force (OMN-28628)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLandingHolds(BaseModel):
    """Base of a frozen landing record that names what it read and did not obey."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    holds_without_force: tuple[str, ...] = Field(
        default=(),
        description=(
            "HOLD rows (hold_row:<id>) and hold words (title_marker:, label_marker:) "
            "read for this record. Only a draft or a grant holds a PR."
        ),
    )


__all__: list[str] = ["ModelLandingHolds"]
