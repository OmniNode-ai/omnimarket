# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which open rows bind their next step and which do not."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelUnboundRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    next_step: str
    missing_binding: str


class ModelBoundRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    bound_by: str


class ModelActiveWorkBindingResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unbound: tuple[ModelUnboundRow, ...] = ()
    bound: tuple[ModelBoundRow, ...] = ()
    terminal_failure_cause: str | None = None

    @property
    def exit_code(self) -> int:
        return 1 if self.unbound else 0
