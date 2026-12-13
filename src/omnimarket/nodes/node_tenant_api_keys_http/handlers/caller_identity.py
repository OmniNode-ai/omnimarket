# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Caller identity of the mount, the same two credentials as POST /v1/workflows: a bearer token or a tenant API key.

A bearer credential goes to the bearer resolver only; a failed bearer is never retried as an API key. An API key is
hashed here and only the digest reaches the store; the key is compared to the prefix as UTF-8 bytes.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping

from omnimarket.handlers.edge_overlay_identity import OverlayBoundTenantIdentity
from omnimarket.models.model_http_tenant_identity import ModelHttpTenantIdentity
from omnimarket.nodes.node_tenant_api_keys_http.handlers.http_dependencies import (
    OVERLAY_ID,
)
from omnimarket.nodes.node_tenant_api_keys_http.protocols.protocol_tenant_api_keys_store import (
    ProtocolTenantApiKeysStore,
)
from omnimarket.protocols.protocol_http_tenant_identity import (
    ProtocolHttpTenantIdentity,
)


def header_value(headers: Mapping[str, str], name: str) -> str:
    wanted = name.lower()
    return next((v for k, v in headers.items() if k.lower() == wanted), "")


def digest_of(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class TenantKeyOrBearerIdentity:
    """Resolve the caller from a bearer token or, without one, from an API key."""

    def __init__(
        self,
        *,
        store: ProtocolTenantApiKeysStore,
        header: str,
        prefix: str,
        bearer: ProtocolHttpTenantIdentity | None = None,
    ) -> None:
        self._store = store
        self._header = header
        self._prefix = prefix.encode("utf-8")
        self._bearer = bearer or OverlayBoundTenantIdentity(OVERLAY_ID)

    async def resolve(
        self, headers: Mapping[str, str]
    ) -> ModelHttpTenantIdentity | None:
        if header_value(headers, "authorization").lower().startswith("bearer "):
            return await self._bearer.resolve(headers)
        presented = header_value(headers, self._header)
        if not presented or not presented.isascii():
            return None
        raw = presented.encode("utf-8")
        if len(raw) < len(self._prefix) or not hmac.compare_digest(
            raw[: len(self._prefix)], self._prefix
        ):
            return None
        return await self._store.resolve_by_key_hash(digest_of(presented))


__all__: list[str] = ["TenantKeyOrBearerIdentity", "digest_of", "header_value"]
