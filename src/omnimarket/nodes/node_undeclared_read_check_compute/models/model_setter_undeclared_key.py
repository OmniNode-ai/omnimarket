# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One overlay key the source reads and no settable_settings row declares."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelSetterUndeclaredKey(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    line: int
    overlay_id: str
    key: str


__all__ = ["ModelSetterUndeclaredKey"]
