# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Answer the caller's own tenant identity; the tenant comes from the resolved identity alone."""

from __future__ import annotations

from omnimarket.models.model_http_tenant_identity import ModelHttpTenantIdentity
from omnimarket.nodes.node_whoami_read_effect.models.model_whoami import (
    ModelWhoamiResponse,
)


class HandlerWhoamiRead:
    """Reads no database and no request field: the answer is the resolved identity itself."""

    def handle(self, request: ModelHttpTenantIdentity) -> ModelWhoamiResponse:
        return ModelWhoamiResponse(
            tenant_id=str(request.tenant_id), tenant_slug=request.tenant_slug
        )
