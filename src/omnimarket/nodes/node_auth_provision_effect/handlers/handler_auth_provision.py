# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""First sign-in creates the tenant; every later call answers the same one."""

from __future__ import annotations

import logging

from omnimarket.models.model_tenant_delegation_projection import (
    ModelTenantReadHttpResponse,
)
from omnimarket.nodes.node_auth_provision_effect.handlers.slug import slug_candidates
from omnimarket.nodes.node_auth_provision_effect.models.model_auth_provision import (
    ModelAuthProvisionRequest,
)
from omnimarket.protocols.protocol_provision_store import (
    ProtocolProvisionStore,
    ProvisionStoreUnavailableError,
)

logger = logging.getLogger(__name__)

FAILED_DETAIL = "Tenant provisioning failed and requires manual intervention. Please contact support."


class HandlerAuthProvision:
    def __init__(self, *, store: ProtocolProvisionStore | None) -> None:
        self._store = store

    async def handle(
        self, request: ModelAuthProvisionRequest
    ) -> ModelTenantReadHttpResponse:
        if self._store is None:
            return ModelTenantReadHttpResponse(
                status_code=503, body={"detail": "tenant store is not configured"}
            )
        subject = request.subject
        try:
            tenant = await self._store.get_or_create(
                subject, slug_candidates(subject.sub, subject.email)
            )
        except ProvisionStoreUnavailableError:
            logger.warning("tenant store unavailable; provision refused")
            return ModelTenantReadHttpResponse(
                status_code=503, body={"detail": "tenant store unavailable"}
            )
        if tenant.provisioning_state == "failed":
            return ModelTenantReadHttpResponse(
                status_code=503, body={"detail": FAILED_DETAIL}
            )
        return ModelTenantReadHttpResponse(
            status_code=200,
            body={
                "tenant_id": str(tenant.tenant_id),
                "tenant_slug": tenant.tenant_slug,
            },
        )
