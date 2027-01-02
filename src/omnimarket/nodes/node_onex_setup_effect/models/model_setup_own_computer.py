# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The key n on a model server's row of /config (OMN-28703)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

__all__ = ["ModelSetupOwnComputer"]


class ModelSetupOwnComputer(BaseModel):
    """Connect this computer with a server of this row, or disconnect it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Literal["local", "openai_compatible"]
    #: What the row said when n was pressed: n does that and never the opposite.
    disconnect: bool
