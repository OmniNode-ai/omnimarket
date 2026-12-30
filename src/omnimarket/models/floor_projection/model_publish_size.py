# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The size of one floor projection publication against the producer's limit (OMN-26167)."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

# The share of the producer's limit above which a publication warns, unless the publisher's overlay declares another.
DEFAULT_SIZE_WARNING_SHARE = 0.8

SizeWarningShare = Annotated[float, Field(gt=0, le=1)]


class ModelFloorProjectionPublishSize(BaseModel):
    """What the producer measures for one record, its request limit and the share of it used."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    size_bytes: int = Field(ge=0)
    limit_bytes: int = Field(gt=0)

    @property
    def share(self) -> float:
        return self.size_bytes / self.limit_bytes

    def statement(self) -> str:
        return (
            f"publication on {self.topic}: {self.size_bytes} of {self.limit_bytes} bytes "
            f"(share {self.share:.3f})"
        )


__all__ = [
    "DEFAULT_SIZE_WARNING_SHARE",
    "ModelFloorProjectionPublishSize",
    "SizeWarningShare",
]
