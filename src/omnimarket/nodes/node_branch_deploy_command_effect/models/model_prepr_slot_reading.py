# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a pre-PR slot bring-up answered for a pr-form omnimarket head (OMN-26637)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelPreprSlotReading(BaseModel):
    """The slot descriptor JSON on ``read``; the reason the slot did not come up on ``refused``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["read", "refused"]
    slot_descriptor: str = ""
    detail: str = ""
