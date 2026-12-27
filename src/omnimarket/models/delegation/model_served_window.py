# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one model server states about the prompt it can take (OMN-23885)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelServedWindow(BaseModel):
    """A server's stated window per place, or why the server could not be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Tokens one request's place holds, input and output together; ``None`` when
    #: the server answered and stated none.
    window_per_place: int | None = None
    #: Set only when the server did not answer.
    unreadable_reason: str | None = None


__all__ = ["ModelServedWindow"]
