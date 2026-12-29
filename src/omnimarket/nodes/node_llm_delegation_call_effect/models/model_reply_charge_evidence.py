# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one provider reply itself says about its charge (OMN-27099)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelReplyChargeEvidence(BaseModel):
    """Read off the raw reply; a value the reply does not state is None, never assumed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The model the reply names, not one confirmed by a model list.
    model: str | None = None
    #: Where inference ran; a US-only answer is billed above the listed price.
    inference_geo: str | None = None
    #: Tokens written to the cache whose lifetime, and so whose price, is not stated.
    unsplit_cache_write_tokens: int = 0


__all__ = ["ModelReplyChargeEvidence"]
