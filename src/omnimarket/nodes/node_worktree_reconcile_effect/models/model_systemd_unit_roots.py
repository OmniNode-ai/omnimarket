# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the unit reader is asked for (OMN-28167)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelSystemdUnitRootsRequest(BaseModel):
    """The service managers to ask, each as the flag ``systemctl`` takes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scopes: tuple[str, ...]


__all__ = ["ModelSystemdUnitRootsRequest"]
