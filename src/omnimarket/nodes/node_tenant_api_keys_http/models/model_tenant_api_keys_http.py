# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, response and route of the tenant API key routes."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretBytes


class EnumTenantApiKeysOperation(StrEnum):
    """The three operations the routes carry."""

    CREATE = "create"
    LIST = "list"
    REVOKE = "revoke"


class EnumTenantApiKeyRevokeOutcome(StrEnum):
    """What a single-key revoke did, scoped to the caller's own tenant."""

    REVOKED = "revoked"
    ALREADY_REVOKED = "already_revoked"
    NOT_FOUND = "not_found"


class ModelTenantApiKeysRequest(BaseModel):
    """What the mount hands the handler: headers for the identity resolver and the operation input."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumTenantApiKeysOperation
    headers: dict[str, str] = Field(default_factory=dict)
    body: SecretBytes | None = None
    key_id: str | None = None
    limit: int = 100
    offset: int = 0


class ModelTenantApiKeysResponse(BaseModel):
    """Status code and JSON body the mount answers with."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status_code: int
    body: dict[str, object] | list[dict[str, object]]


class ModelTenantApiKeyListItem(BaseModel):
    """One key row as a customer sees it: no digest, no secret."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    name: str
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None = None


class ModelTenantApiKeysRoute(BaseModel):
    """Operation, method and path of one declared route (the path holds the mount prefix)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumTenantApiKeysOperation
    method: Literal["POST", "GET", "DELETE"]
    path: str = Field(..., pattern=r"^/[A-Za-z0-9._~/{}\-]+$")
    authorization: Literal["tenant"]


__all__: list[str] = [
    "EnumTenantApiKeyRevokeOutcome",
    "EnumTenantApiKeysOperation",
    "ModelTenantApiKeyListItem",
    "ModelTenantApiKeysRequest",
    "ModelTenantApiKeysResponse",
    "ModelTenantApiKeysRoute",
]
