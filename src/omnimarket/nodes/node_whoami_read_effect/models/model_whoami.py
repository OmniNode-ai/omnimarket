# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The body of GET /v1/whoami: the caller's own resolved tenant, as the onex-api route answered."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelWhoamiResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    tenant_slug: str


__all__: list[str] = ["ModelWhoamiResponse"]
