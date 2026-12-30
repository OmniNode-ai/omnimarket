# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The part of onex-api that takes a provider key, for tests (OMN-27629 AC16).

Written from the router of onex-api as of 29 December 2026. What that router imports from omnimarket is imported here too: the
body, the refusals and the function that stores a key. Copied by hand are the address,
the sign-in header and the shapes of a refusal. Every other address answers 404.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from omnibase_spi.protocols.services import ProtocolSecretStore

from omnimarket.handlers.routing.byok_model_discovery import ModelByokModelDiscovery
from omnimarket.models.model_inference_credential_response import (
    ModelInferenceCredentialResponse,
)
from omnimarket.projection.credential_publisher import (
    CredentialKeyRefusedError,
    ModelInferenceCredentialCreateRequest,
    register_inference_credential,
)

KEYS_PATH = "/v1/tenants/me/inference-credentials"


class SecretStore:
    """Holds what the server stored."""

    def __init__(self) -> None:
        self.secrets: dict[str, str] = {}

    async def set_secret(self, key: str, value: str) -> bool:
        self.secrets[key] = value
        return True


class Bus:
    """Holds what the server published."""

    def __init__(self) -> None:
        self.events: list[str] = []

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def publish_envelope(
        self, envelope: Any, topic: str, *, key: bytes | None = None
    ) -> None:
        self.events.append(envelope.model_dump_json())


class OnexApiStandIn:
    """``tenants`` maps each cloud key to the tenant it signs in."""

    def __init__(self, tenants: Mapping[str, str]) -> None:
        self.store, self.bus = SecretStore(), Bus()
        #: Every request that arrived: its path and its raw body.
        self.arrived: list[tuple[str, bytes]] = []
        #: How the provider answers the check of the key; a working key by default.
        self.provider: dict[str, Any] = {"outcome": "resolved", "model": "m/chosen"}
        #: Answered in place of the route's own answer.
        self.instead: Response | None = None
        self._tenants = tenants
        self.app = FastAPI()
        self.app.post(
            KEYS_PATH, status_code=201, response_model=ModelInferenceCredentialResponse
        )(self._create)
        self.app.middleware("http")(self._sign_in)
        self.app.exception_handler(RequestValidationError)(self._wrong_field)

    async def _sign_in(self, request: Request, call_next: Any) -> Any:
        self.arrived.append((request.url.path, await request.body()))
        if request.headers.get("x-api-key", "") not in self._tenants:
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        return self.instead or await call_next(request)

    async def _wrong_field(self, _request: Request, error: Exception) -> JSONResponse:
        assert isinstance(error, RequestValidationError)
        said = [{k: e[k] for k in ("type", "loc", "msg")} for e in error.errors()]
        return JSONResponse({"detail": said}, status_code=422)

    async def _create(
        self, body: ModelInferenceCredentialCreateRequest, request: Request
    ) -> ModelInferenceCredentialResponse:
        async def ask_provider(*_a: Any, **_k: Any) -> ModelByokModelDiscovery:
            return ModelByokModelDiscovery(
                provider=body.provider, plan="default", **self.provider
            )

        try:
            return await register_inference_credential(
                body,
                tenant_id=self._tenants[request.headers["x-api-key"]],
                secret_store=cast(ProtocolSecretStore, self.store),
                event_bus=self.bus,
                model_discoverer=ask_provider,
            )
        except CredentialKeyRefusedError as refused:
            detail = {
                "code": "BYOK_KEY_REFUSED",
                "outcome": refused.outcome,
                "message": str(refused),
            }
            raise HTTPException(status_code=422, detail=detail) from refused
