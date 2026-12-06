# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant a provision call answers: the one row a Keycloak subject owns."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelProvisionedTenant(BaseModel):
    """One tenant row keyed by the Keycloak subject that created it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: UUID
    tenant_slug: str = Field(..., min_length=1)
    provisioning_state: str = Field(..., min_length=1)


__all__: list[str] = ["ModelProvisionedTenant"]
