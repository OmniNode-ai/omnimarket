# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The auth provision overlay: every deployment fact the node needs, found by reference.

Found at ``<root>/node_auth_provision_effect/overlay.yaml`` under a root named in ``ONEX_SKILL_OVERLAY_ROOTS``; the
package ships ``overlay.example.yaml`` with synthetic values. Nothing has a default. The database address and the Keycloak
admin client secret are never in the overlay: each is the logical name the secret store resolves.
"""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.edge_bearer_jwt_claims import BearerJwtClaimsVerifier
from omnimarket.handlers.edge_bearer_jwt_identity import JwksSigningKeyProvider
from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.model_edge_identity_overlay import ModelEdgeIdentityOverlay
from omnimarket.nodes.node_auth_provision_effect.handlers.auth_provision_postgres import (
    AuthProvisionPostgres,
    AuthProvisionStoreUnavailableError,
)
from omnimarket.nodes.node_auth_provision_effect.handlers.keycloak_user_patcher import (
    KeycloakAdminUserPatcher,
)

NODE_NAME = "node_auth_provision_effect"


class ModelAuthProvisionDatabaseOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dsn_secret: str = Field(min_length=1)
    max_pool_size: int = Field(ge=1)
    query_timeout_seconds: float = Field(gt=0)


class ModelAuthProvisionKeycloakOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    admin_base_url: str = Field(min_length=1)
    realm: str = Field(min_length=1)
    admin_client_id: str = Field(min_length=1)
    admin_client_secret_secret: str = Field(min_length=1)


class ModelAuthProvisionOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    secret_resolver_config_path: str = Field(min_length=1)
    identity: ModelEdgeIdentityOverlay
    database: ModelAuthProvisionDatabaseOverlay
    keycloak: ModelAuthProvisionKeycloakOverlay


def load_overlay(environ: Mapping[str, str] | None = None) -> ModelAuthProvisionOverlay:
    return load_structured_overlay(NODE_NAME, ModelAuthProvisionOverlay, environ)


async def _secret(config_path: str, name: str) -> str:
    from omnimarket.inference.secret_store_resolver import secret_store_from_config_path

    value = await secret_store_from_config_path(config_path).get_secret(name)
    if not value:
        raise AuthProvisionStoreUnavailableError("a declared secret has no value")
    return str(value)


def build_verifier(overlay: ModelAuthProvisionOverlay) -> BearerJwtClaimsVerifier:
    return BearerJwtClaimsVerifier(
        overlay.identity, JwksSigningKeyProvider(overlay.identity)
    )


def build_store(overlay: ModelAuthProvisionOverlay) -> AuthProvisionPostgres:
    async def dsn() -> str:
        return await _secret(
            overlay.secret_resolver_config_path, overlay.database.dsn_secret
        )

    return AuthProvisionPostgres(
        dsn_resolver=dsn,
        max_pool_size=overlay.database.max_pool_size,
        query_timeout_seconds=overlay.database.query_timeout_seconds,
    )


class OverlayKeycloakPatcher:
    """Reads the admin client secret when the first patch needs it, never at import or mount."""

    def __init__(self, overlay: ModelAuthProvisionOverlay) -> None:
        self._overlay = overlay

    async def patch(self, *, sub: str, tenant_id: UUID, tenant_slug: str) -> None:
        keycloak = self._overlay.keycloak
        secret = await _secret(
            self._overlay.secret_resolver_config_path,
            keycloak.admin_client_secret_secret,
        )
        await KeycloakAdminUserPatcher(
            admin_base_url=keycloak.admin_base_url,
            realm=keycloak.realm,
            client_id=keycloak.admin_client_id,
            client_secret=secret,
        ).patch(sub=sub, tenant_id=tenant_id, tenant_slug=tenant_slug)


__all__ = [
    "NODE_NAME",
    "ModelAuthProvisionOverlay",
    "OverlayKeycloakPatcher",
    "build_store",
    "build_verifier",
    "load_overlay",
]
