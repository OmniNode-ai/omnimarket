# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Create, list and revoke a tenant's gateway keys for a resolved caller.

Ported from the hosted onex-api's key routes. The caller is resolved first, with the gateway's credentials (bearer or
tenant key); nothing is read or written for a caller that does not resolve. Every statement is scoped to the caller's
tenant, so another tenant's key id answers 404 (never 403) and cannot be probed. Create generates the key in this
process, stores its sha256 digest only and returns the key once in the response; the key is never logged, never
stored and never published.
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable
from typing import Any
from uuid import UUID

from omnimarket.nodes.node_tenant_api_keys_http.handlers.caller_identity import (
    digest_of,
    header_value,
)
from omnimarket.nodes.node_tenant_api_keys_http.handlers.http_dependencies import (
    ApiKeySettings,
)
from omnimarket.nodes.node_tenant_api_keys_http.models.model_tenant_api_keys_http import (
    EnumTenantApiKeyRevokeOutcome,
    EnumTenantApiKeysOperation,
    ModelTenantApiKeysRequest,
    ModelTenantApiKeysResponse,
)
from omnimarket.nodes.node_tenant_api_keys_http.protocols.protocol_tenant_api_keys_store import (
    ProtocolTenantApiKeysStore,
    TenantApiKeyInvalidTenantError,
    TenantApiKeyNameConflictError,
)
from omnimarket.protocols.protocol_http_tenant_identity import (
    ProtocolHttpTenantIdentity,
)

logger = logging.getLogger(__name__)

CREDENTIAL_ABSENT = "auth.credential.absent"
CREDENTIAL_INVALID = "auth.credential.invalid"
NAME_CONFLICT_DETAIL = (
    "That label is already in use by one of your active API keys. "
    "Choose a different label, or revoke the existing key first."
)
_SECRET_BYTES = 32


def _answer(
    status_code: int, body: dict[str, object] | list[dict[str, object]]
) -> ModelTenantApiKeysResponse:
    return ModelTenantApiKeysResponse(status_code=status_code, body=body)


def _new_secret() -> str:
    return secrets.token_urlsafe(_SECRET_BYTES)


class HandlerTenantApiKeys:
    """Refuse before any read or write unless the caller resolves to a tenant."""

    def __init__(
        self,
        *,
        store: ProtocolTenantApiKeysStore,
        identity: ProtocolHttpTenantIdentity,
        settings: ApiKeySettings,
        new_secret: Callable[[], str] = _new_secret,
    ) -> None:
        self._store = store
        self._identity = identity
        self._settings = settings
        self._new_secret = new_secret

    async def handle(
        self, request: ModelTenantApiKeysRequest
    ) -> ModelTenantApiKeysResponse:
        try:
            caller = await self._identity.resolve(request.headers)
        except Exception as exc:
            logger.warning("caller identity resolver failed (%s)", type(exc).__name__)
            return _answer(503, {"detail": "authentication is temporarily unavailable"})
        if caller is None:
            presented = bool(
                header_value(request.headers, self._settings.header)
            ) or bool(header_value(request.headers, "authorization"))
            return _answer(
                401,
                {
                    "detail": "Unauthorized",
                    "code": CREDENTIAL_INVALID if presented else CREDENTIAL_ABSENT,
                },
            )
        match request.operation:
            case EnumTenantApiKeysOperation.CREATE:
                return await self._create(request, caller.tenant_id)
            case EnumTenantApiKeysOperation.LIST:
                return await self._list(request, caller.tenant_id)
            case EnumTenantApiKeysOperation.REVOKE:
                return await self._revoke(request, caller.tenant_id)

    def _name(
        self, request: ModelTenantApiKeysRequest
    ) -> str | ModelTenantApiKeysResponse:
        if request.body is None:
            return _answer(422, {"detail": "request body required"})
        try:
            decoded: Any = json.loads(request.body.get_secret_value())
        except (ValueError, UnicodeDecodeError):
            return _answer(400, {"detail": "request body must be valid JSON"})
        name = decoded.get("name") if isinstance(decoded, dict) else None
        if not isinstance(name, str):
            return _answer(422, {"detail": "name is required"})
        name = name.strip()
        low, high = self._settings.name_min_length, self._settings.name_max_length
        if not low <= len(name) <= high:
            return _answer(422, {"detail": f"name must be {low} to {high} characters"})
        return name

    async def _create(
        self, request: ModelTenantApiKeysRequest, tenant_id: UUID
    ) -> ModelTenantApiKeysResponse:
        name = self._name(request)
        if isinstance(name, ModelTenantApiKeysResponse):
            return name
        plaintext = self._settings.prefix + self._new_secret()
        try:
            created = await self._store.insert_key(
                tenant_id=tenant_id, name=name, key_hash=digest_of(plaintext)
            )
        except TenantApiKeyNameConflictError:
            return _answer(409, {"detail": NAME_CONFLICT_DETAIL})
        except TenantApiKeyInvalidTenantError:
            return _answer(400, {"detail": "invalid tenant"})
        except Exception as exc:
            logger.warning("api key create failed (%s)", type(exc).__name__)
            return _answer(503, {"detail": "failed to create API key"})
        body: dict[str, object] = created.model_dump(mode="json")
        body["plaintext_key"] = plaintext
        return _answer(201, body)

    async def _list(
        self, request: ModelTenantApiKeysRequest, tenant_id: UUID
    ) -> ModelTenantApiKeysResponse:
        if not 1 <= request.limit <= self._settings.max_limit:
            return _answer(
                422, {"detail": f"limit must be 1 to {self._settings.max_limit}"}
            )
        if request.offset < 0:
            return _answer(422, {"detail": "offset cannot be negative"})
        try:
            rows = await self._store.list_for_tenant(
                tenant_id, limit=request.limit, offset=request.offset
            )
        except Exception as exc:
            logger.warning("api key list failed (%s)", type(exc).__name__)
            return _answer(503, {"detail": "failed to list API keys"})
        return _answer(200, [row.model_dump(mode="json") for row in rows])

    async def _revoke(
        self, request: ModelTenantApiKeysRequest, tenant_id: UUID
    ) -> ModelTenantApiKeysResponse:
        try:
            key_id = UUID(request.key_id or "")
        except ValueError:
            return _answer(422, {"detail": "key id must be a UUID"})
        try:
            outcome = await self._store.revoke_key(tenant_id=tenant_id, key_id=key_id)
        except Exception as exc:
            logger.warning("api key revoke failed (%s)", type(exc).__name__)
            return _answer(503, {"detail": "failed to revoke API key"})
        if outcome is EnumTenantApiKeyRevokeOutcome.NOT_FOUND:
            return _answer(404, {"detail": "API key not found"})
        return _answer(
            200,
            {
                "ok": True,
                "already_revoked": outcome
                is EnumTenantApiKeyRevokeOutcome.ALREADY_REVOKED,
            },
        )


__all__: list[str] = ["HandlerTenantApiKeys"]
