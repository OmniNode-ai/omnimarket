# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the content length parity check (OMN-24302)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelContentLengthParityRequest(BaseModel):
    """What a synthetic event looked like when published and when read back from the store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    published_chars: int = Field(
        ge=0, description="Length of the body the synthetic event published"
    )
    stored_chars: int = Field(
        ge=0, description="Total length of the stored rows' content, chunks summed"
    )
    published_sha256: str | None = Field(
        default=None, description="sha256 of the published body"
    )
    stored_sha256: str | None = Field(
        default=None, description="sha256 of the stored content chunks concatenated"
    )
    stored_truncated: bool = Field(
        default=False, description="Whether any stored row says a cap cut it"
    )
    stored_redaction_state: str | None = Field(
        default=None,
        description="A redaction_state any stored row carries; none is expected",
    )


class ModelContentLengthParityResult(BaseModel):
    """The verdict: whole when every field agrees, otherwise each reason named."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: Literal["whole", "cut"]
    reasons: tuple[str, ...] = ()
    published_chars: int
    stored_chars: int
