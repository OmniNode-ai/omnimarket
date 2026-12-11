# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""POST /v1/auth/provision: the first sign-in of a Keycloak user creates the tenant, a later one returns it.

Ported from the onex-api provision route. The tenant row is written first, as ``NEEDS_KC_PATCH``, in one transaction that
is keyed by the Keycloak ``sub`` (one tenant per ``sub`` however often the request is retried); the Keycloak attribute
patch follows, and an unpatched tenant is retried on the next call up to ``KC_PATCH_MAX_ATTEMPTS`` times.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from omnimarket.nodes.node_auth_provision_effect.handlers.slug_rules import (
    is_valid_slug,
    last_resort_slug,
    resolve_slug,
    slug_with_suffix,
)
from omnimarket.nodes.node_auth_provision_effect.models.model_auth_provision import (
    ModelAuthProvisionRequest,
    ModelAuthProvisionResponse,
    ModelAuthProvisionResult,
    ModelProvisionTenantRow,
)
from omnimarket.nodes.node_auth_provision_effect.protocols.protocol_auth_provision_store import (
    ProtocolAuthProvisionStore,
)
from omnimarket.nodes.node_auth_provision_effect.protocols.protocol_keycloak_user_patcher import (
    ProtocolKeycloakUserPatcher,
)

logger = logging.getLogger(__name__)

BOOTSTRAP_TOKEN_TTL_SECONDS = 300
KC_PATCH_MAX_ATTEMPTS = 10


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _detail(status_code: int, detail: str) -> ModelAuthProvisionResult:
    return ModelAuthProvisionResult(status_code=status_code, body={"detail": detail})


class HandlerAuthProvision:
    def __init__(
        self,
        *,
        store: ProtocolAuthProvisionStore,
        patcher: ProtocolKeycloakUserPatcher,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._store = store
        self._patcher = patcher
        self._clock = clock

    async def handle(
        self, request: ModelAuthProvisionRequest
    ) -> ModelAuthProvisionResult:
        existing = await self._store.find_by_sub(request.sub)
        if existing is not None:
            return await self._existing(existing, request.sub)
        if not request.email:
            return _detail(400, "Token missing 'email' or 'preferred_username' claim")
        candidate = resolve_slug(request.email, request.sub)
        row, created = await self._store.create_for_sub(
            sub=request.sub,
            email=request.email,
            candidate_slug=candidate,
            fallback_slug=(
                slug_with_suffix(candidate, request.sub)
                if is_valid_slug(candidate)
                else last_resort_slug(request.sub)
            ),
        )
        if not created:
            return await self._existing(row, request.sub)
        await self._patch(row, request.sub, first_attempt=True)
        return await self._issue(row, request.sub)

    async def _existing(
        self, row: ModelProvisionTenantRow, sub: str
    ) -> ModelAuthProvisionResult:
        if row.provisioning_state == "active":
            return await self._issue(row, sub)
        if row.provisioning_state == "NEEDS_KC_PATCH":
            if row.kc_patch_attempt_count >= KC_PATCH_MAX_ATTEMPTS:
                await self._store.mark_failed(
                    tenant_id=row.tenant_id, reason="Max KC patch attempts reached"
                )
                return _detail(
                    503,
                    "Tenant provisioning failed after maximum retry attempts. Please contact support.",
                )
            if not await self._patch(row, sub, first_attempt=False):
                return _detail(
                    503, "Keycloak attribute patch failed; will retry on next call"
                )
            return await self._issue(row, sub)
        return _detail(
            503,
            "Tenant provisioning failed and requires manual intervention. Please contact support.",
        )

    async def _patch(
        self, row: ModelProvisionTenantRow, sub: str, *, first_attempt: bool
    ) -> bool:
        """Patch Keycloak and record the result; a first-attempt failure never fails the request."""
        try:
            await self._patcher.patch(
                sub=sub,
                tenant_id=row.tenant_id,
                tenant_slug=row.tenant_slug,
            )
        except Exception as exc:
            logger.warning(
                "auth provision: Keycloak patch failed for tenant %s (%s)",
                row.tenant_slug,
                type(exc).__name__,
            )
            await self._store.record_patch_result(
                tenant_id=row.tenant_id,
                error=str(exc)[:500] or type(exc).__name__,
            )
            return first_attempt
        await self._store.record_patch_result(tenant_id=row.tenant_id, error=None)
        return True

    async def _issue(
        self, row: ModelProvisionTenantRow, sub: str
    ) -> ModelAuthProvisionResult:
        token = secrets.token_urlsafe(32)
        expires_at = self._clock() + timedelta(seconds=BOOTSTRAP_TOKEN_TTL_SECONDS)
        try:
            await self._store.store_bootstrap_token(
                token=token,
                tenant_id=row.tenant_id,
                tenant_slug=row.tenant_slug,
                sub=sub,
                expires_at=expires_at,
            )
        except Exception:
            logger.exception("auth provision: bootstrap token not persisted")
            return _detail(503, "Could not issue a bootstrap token; please retry")
        body = ModelAuthProvisionResponse(
            tenant_id=str(row.tenant_id),
            tenant_slug=row.tenant_slug,
            bootstrap_token=token,
            bootstrap_token_expires_at=expires_at,
        )
        return ModelAuthProvisionResult(
            status_code=200, body=body.model_dump(mode="json")
        )
