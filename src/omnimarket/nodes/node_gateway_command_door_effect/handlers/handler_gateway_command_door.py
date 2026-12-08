# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command door's rules. The tenant comes from the verified claims only; a tenant named in a body is compared and
refused when it differs, never used."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_batch_ingest import (
    ModelVerifiedClaims,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_tenant_bindings import (
    ProtocolTenantBindings,
)
from omnimarket.nodes.node_gateway_command_door_effect.models.model_command_door import (
    ModelDoorResponse,
    ModelResultRequest,
    ModelSendRequest,
    ModelStoredCommand,
)
from omnimarket.nodes.node_gateway_command_door_effect.overlay import (
    ModelCommandLimits,
)
from omnimarket.nodes.node_gateway_command_door_effect.store import (
    CommandStore,
    StoreRefusedError,
)


def _refuse(status: int, reason: str) -> ModelDoorResponse:
    return ModelDoorResponse(status_code=status, body={"error": reason})


def _wire(command: ModelStoredCommand) -> dict[str, Any]:
    return {
        "command_id": command.command_id,
        "kind": command.kind,
        "correlation_id": command.correlation_id,
        "tenant_id": command.tenant_id,
        "target_runtime_id": command.target_runtime_id,
        "origin_subject": command.origin_subject,
        "delivery_count": command.delivery_count,
        "payload": command.payload,
    }


class HandlerGatewayCommandDoor:
    def __init__(
        self,
        *,
        limits: ModelCommandLimits,
        bindings: ProtocolTenantBindings,
        store: CommandStore,
    ) -> None:
        self._limits = limits
        self._bindings = bindings
        self._store = store

    def _tenant_refusal(self, claims: ModelVerifiedClaims) -> ModelDoorResponse | None:
        binding = self._bindings.binding_for(claims.tenant_id)
        if binding is None:
            return _refuse(403, "tenant-unknown")
        if binding.status != "active":
            return _refuse(403, "tenant-retired")
        if binding.tenant_slug != claims.tenant_slug:
            return _refuse(403, "tenant-slug-mismatch")
        return None

    async def send(
        self, claims: ModelVerifiedClaims, document: object
    ) -> ModelDoorResponse:
        refusal = self._tenant_refusal(claims)
        if refusal is not None:
            return refusal
        try:
            request = ModelSendRequest.model_validate(document)
        except ValidationError:
            return _refuse(422, "send-invalid")
        if request.tenant_id is not None and request.tenant_id != claims.tenant_id:
            return _refuse(403, "tenant-mismatch")
        payload_tenant = request.payload.get("tenant_id")
        if payload_tenant is not None and payload_tenant != claims.tenant_id:
            return _refuse(403, "tenant-mismatch")
        if request.kind not in self._limits.allowed_kinds:
            return _refuse(422, "kind-not-allowed")
        try:
            command = await self._store.enqueue(
                claims.tenant_id, claims.subject, request
            )
        except StoreRefusedError as exc:
            return _refuse(exc.status, exc.reason)
        return ModelDoorResponse(
            status_code=202,
            body={
                "command_id": command.command_id,
                "correlation_id": command.correlation_id,
            },
        )

    async def pull(
        self, claims: ModelVerifiedClaims, runtime_id: str, wait_s: float
    ) -> ModelDoorResponse:
        refusal = self._tenant_refusal(claims)
        if refusal is not None:
            return refusal
        if not runtime_id or len(runtime_id) > 128:
            return _refuse(422, "runtime-id-invalid")
        wait = max(0.0, min(wait_s, self._limits.max_wait_s))
        command = await self._store.pull(claims.tenant_id, runtime_id, wait)
        if command is None:
            return ModelDoorResponse(status_code=204, body=None)
        return ModelDoorResponse(status_code=200, body=_wire(command))

    async def post_result(
        self, claims: ModelVerifiedClaims, document: object
    ) -> ModelDoorResponse:
        refusal = self._tenant_refusal(claims)
        if refusal is not None:
            return refusal
        try:
            result = ModelResultRequest.model_validate(document)
        except ValidationError:
            return _refuse(422, "result-invalid")
        try:
            await self._store.complete(claims.tenant_id, result)
        except StoreRefusedError as exc:
            return _refuse(exc.status, exc.reason)
        return ModelDoorResponse(
            status_code=202, body={"command_id": result.command_id}
        )

    async def get_result(
        self, claims: ModelVerifiedClaims, command_id: str
    ) -> ModelDoorResponse:
        refusal = self._tenant_refusal(claims)
        if refusal is not None:
            return refusal
        try:
            command = await self._store.read(claims.tenant_id, command_id)
        except StoreRefusedError as exc:
            return _refuse(exc.status, exc.reason)
        if command.result is None:
            return ModelDoorResponse(
                status_code=200,
                body={"command_id": command_id, "state": "pending"},
            )
        return ModelDoorResponse(
            status_code=200,
            body={
                "command_id": command_id,
                "state": "done",
                "correlation_id": command.correlation_id,
                **command.result.model_dump(exclude={"command_id"}),
            },
        )


__all__ = ["HandlerGatewayCommandDoor"]
