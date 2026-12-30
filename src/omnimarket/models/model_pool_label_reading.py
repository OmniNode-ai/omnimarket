# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One Claude token-pool label's measured usage.

Shared by the pool effect, which stores what each label's lanes report, and the usage verdict
compute, which judges it.
"""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelPoolLabelReading(BaseModel):
    """What the pool effect measured for one label, at the instant it read it.

    A utilization is a fraction of the window's limit, 0.0 to 1.0; a
    percent-scaled value such as 42 is refused by validation, never clamped.
    Labels only: a token or secret value never appears here or in any result.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(..., min_length=1)
    read_at: AwareDatetime | None = Field(
        None, description="When the usage record was read."
    )
    five_hour_utilization: float | None = Field(None, ge=0, le=1)
    five_hour_resets_at: AwareDatetime | None = None
    seven_day_utilization: float | None = Field(None, ge=0, le=1)
    seven_day_resets_at: AwareDatetime | None = None
    limited_until: AwareDatetime | None = Field(
        None, description="The pool's own limited mark for this label."
    )
    revoked: bool = False


__all__ = ["ModelPoolLabelReading"]
