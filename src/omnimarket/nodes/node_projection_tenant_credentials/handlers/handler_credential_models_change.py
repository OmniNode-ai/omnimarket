# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A models-only change of a saved key on the sync stores (OMN-28770).

The deployed writer is ``HandlerTenantCredentialsProjectionRunner``. This
handler gives the local store and the sync Postgres store the same rows, through
the atomic two-statement write those stores already have: the key row changes
under its version, and only then does a route on that key take the new models.
No statement sets ``secret_ref`` or inserts a row, so no route moves.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from types import MappingProxyType
from typing import Any

from omnimarket.models.model_credential_models_changed import (
    ModelCredentialModelsChangedEvent,
)
from omnimarket.models.model_credential_route_write import ModelCredentialRouteWrite
from omnimarket.protocols.protocol_credential_route_write import (
    ProtocolCredentialRouteWrite,
)

logger = logging.getLogger(__name__)


class HandlerCredentialModelsChange:
    """Prepare and apply one models-only change of a saved key."""

    def handle(
        self, request: ModelCredentialModelsChangedEvent
    ) -> ModelCredentialRouteWrite:
        """Bind the change under the tenant form ``request`` names."""

        def key_write(bind: Callable[[str], str], models: str) -> str:
            return (
                f"UPDATE tenant_inference_credentials SET models = {models}, "
                "version = version + 1 "
                f"WHERE api_key_ref = {bind('secret_ref')} "
                f"AND tenant_id = {bind('tenant_id')} "
                f"AND provider = {bind('provider')} AND revoked_at IS NULL "
                f"AND version = {bind('expected_version')} RETURNING version"
            )

        def route_write(bind: Callable[[str], str], models: str, now: str) -> str:
            return (
                "UPDATE delegation_routing_tenant_overlay SET "
                f"model_name = {bind('model_name')}, models = {models}, "
                f"version = version + 1, updated_at = {now} "
                f"WHERE tenant_id = {bind('tenant_id')} "
                f"AND secret_ref = {bind('secret_ref')} RETURNING version"
            )

        def key_read(bind: Callable[[str], str]) -> str:
            return (
                "SELECT version FROM tenant_inference_credentials "
                f"WHERE api_key_ref = {bind('secret_ref')} "
                f"AND tenant_id = {bind('tenant_id')}"
            )

        def named(key: str) -> str:
            return f":{key}"

        def pyformat(key: str) -> str:
            return f"%({key})s"

        parameters: dict[str, object] = {
            "tenant_id": request.tenant_id,
            "provider": request.provider,
            "secret_ref": request.api_key_ref,
            "models": list(request.models),
            "model_name": request.models[0],
            "expected_version": request.expected_version,
        }
        return ModelCredentialRouteWrite(
            row=MappingProxyType(parameters),
            expected_version=request.expected_version,
            parameters=MappingProxyType(parameters),
            sqlite_write=key_write(named, ":models"),
            postgres_write=key_write(pyformat, "%(models)s::JSONB"),
            sqlite_models_write=route_write(
                named, ":models", "strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')"
            ),
            postgres_models_write=route_write(pyformat, "%(models)s::JSONB", "NOW()"),
            sqlite_read=key_read(named),
            postgres_read=key_read(pyformat),
            # The key may have no route: that is not a failed change.
            require_models_target=False,
        )

    def apply(self, data: dict[str, Any], db: object) -> bool:
        """Apply one event to a sync store; report whether the key changed.

        Raises ``ValueError`` for a malformed event. The key is looked up under
        each stored form of the tenant.
        """
        # Imported here: that module loads the sync stores, which import this
        # node's package, which exports this handler.
        from omnimarket.handlers.tenant_identity_forms import (
            sync_tenant_identity_forms,
        )

        event = ModelCredentialModelsChangedEvent.model_validate(data)
        if not isinstance(db, ProtocolCredentialRouteWrite):
            raise TypeError("Credential store does not support an atomic models change")
        for tenant_form in sync_tenant_identity_forms(db, event.tenant_id):
            plan = self.handle(event.model_copy(update={"tenant_id": tenant_form}))
            applied, _version = db.replace_credential_route(plan)
            if applied:
                return True
        logger.warning(
            "credential_models_change_refused tenant_id=%s expected_version=%s",
            event.tenant_id,
            event.expected_version,
        )
        return False
