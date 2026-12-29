# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowBacklog of the CI overflow decision."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from omnimarket.models.ci_overflow.enum_overflow_read import EnumOverflowRead


class ModelOverflowBacklog(BaseModel):
    """The waiting runs. held_up_runs is missing exactly when read is FAILED."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read: EnumOverflowRead
    held_up_runs: int | None

    @model_validator(mode="after")
    def count_is_missing_exactly_when_failed(self) -> Self:
        if (self.held_up_runs is None) != (self.read is EnumOverflowRead.FAILED):
            raise ValueError("held_up_runs is missing exactly when the read failed")
        return self


__all__ = ["ModelOverflowBacklog"]
