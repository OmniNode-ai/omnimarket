# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The caller identity GET /v1/whoami answers, and the request that carries it."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelWhoamiRequest(BaseModel):
    """The tenant the edge resolved from the bearer token; never read from the request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: UUID
    tenant_slug: str = Field(..., min_length=1)


__all__: list[str] = ["ModelWhoamiRequest"]
