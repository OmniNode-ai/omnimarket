# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Echo the caller's own resolved tenant identity (port of the onex-api whoami route)."""

from __future__ import annotations

from omnimarket.models.model_tenant_delegation_projection import (
    ModelTenantReadHttpResponse,
)
from omnimarket.nodes.node_whoami_read_effect.models.model_whoami import (
    ModelWhoamiRequest,
)


class HandlerWhoamiRead:
    """The answer holds the resolved identity only, so it can never name another tenant."""

    async def handle(self, request: ModelWhoamiRequest) -> ModelTenantReadHttpResponse:
        return ModelTenantReadHttpResponse(
            status_code=200,
            body={
                "tenant_id": str(request.tenant_id),
                "tenant_slug": request.tenant_slug,
            },
        )
