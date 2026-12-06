# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of POST /v1/auth/provision: what a verified sign-in carries and what the tenant row holds."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelAuthProvisionRequest(BaseModel):
    """The verified Keycloak claims a sign-in carries; the tenant is looked up by ``sub``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sub: str = Field(min_length=1)
    email: str = ""
    email_verified: bool = False


class ModelProvisionTenantRow(BaseModel):
    """The tenant row of one signed-up user, as the ``tenants`` table holds it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: UUID
    tenant_slug: str
    provisioning_state: str
    kc_patch_attempt_count: int = 0


class ModelEffectiveDatabaseRole(BaseModel):
    """The role the runtime's own connection runs as, read from inside the runtime (``current_user``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role_name: str
    is_superuser: bool
    bypasses_rls: bool

    @property
    def enforces_row_level_security(self) -> bool:
        """A superuser or ``BYPASSRLS`` role is never bound by a row-level-security policy."""
        return not (self.is_superuser or self.bypasses_rls)


class ModelAuthProvisionResponse(BaseModel):
    """The 200 body, with the same four keys the onex-api route answered."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    tenant_slug: str
    bootstrap_token: str
    bootstrap_token_expires_at: datetime


class ModelAuthProvisionResult(BaseModel):
    """A status and a JSON body."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status_code: int
    body: dict[str, Any]


__all__: list[str] = [
    "ModelAuthProvisionRequest",
    "ModelAuthProvisionResponse",
    "ModelAuthProvisionResult",
    "ModelEffectiveDatabaseRole",
    "ModelProvisionTenantRow",
]
