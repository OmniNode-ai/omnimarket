# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The providers of the cloud environment in use (OMN-28737): their list, one key saved after
the person's yes, and the models of a saved key.

A key is sent once, by the client that `onex secret register-tenant-key` uses. It goes into no
log and no result."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx
from omnibase_core.cli.cli_user_config import user_config_path
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from omnibase_infra.gateway.models.model_gateway_api_key import (
    ModelGatewayApiKeyCredential,
)
from pydantic import BaseModel, TypeAdapter, ValidationError

from omnimarket.handlers.model_scope_record import only_own_models
from omnimarket.handlers.routing.gateway_tenant_key_client import (
    GatewayKeyRegistrationError,
    register_through_gateway,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.models.enum_cloud_sync import (
    EnumCloudSyncStatus,
    EnumCloudSyncWhy,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.models.model_cloud_provider_sync import (
    ModelCloudEnvironment,
    ModelCloudKeyYes,
    ModelCloudProvider,
    ModelCloudProviderKeySaveRequest,
    ModelCloudProviderListRequest,
    ModelCloudProviderListResult,
    ModelCloudProviderModelsChangeRequest,
    ModelCloudProviderSyncSettings,
    ModelCloudSyncResult,
)

__all__ = [
    "HandlerCloudProviderKeySave",
    "HandlerCloudProviderList",
    "HandlerCloudProviderModelsChange",
    "create_cloud_provider_container",
]

#: No such route: a server from before provider keys came over the gateway.
_NO_ROUTE = (httpx.codes.NOT_FOUND, httpx.codes.METHOD_NOT_ALLOWED)
#: What the server says for a key that is not there; an unknown route says something else.
_KEY_GONE = "inference credential not found"


class CloudNotUsableError(Exception):
    """Nothing was sent, or the list was not read."""

    def __init__(self, why: EnumCloudSyncWhy) -> None:
        super().__init__(why.value)
        self.why = why


class ModelStoredKey(BaseModel):
    """One row of the cloud's key list. It never carries the key."""

    api_key_ref: str
    provider: str
    created_at: datetime
    revoked_at: datetime | None = None
    models: list[str] | None = None
    version: int | None = None


_ROWS = TypeAdapter(list[ModelStoredKey])


class CloudProviderSession:
    """The environment in use, with the cloud key read once: a change of environment or
    team in another window cannot turn a request already begun."""

    def __init__(
        self,
        environment: ModelCloudEnvironment,
        cloud_key: ModelGatewayApiKeyCredential,
        settings: ModelCloudProviderSyncSettings,
    ) -> None:
        self.environment = environment
        self.api_key = cloud_key.api_key
        self.team = cloud_key.tenant_slug
        self.settings = settings

    def http(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.environment.gateway, timeout=self.settings.timeout_seconds
        )

    def request(
        self, operation: str, *, ref: str = "", body: object = None
    ) -> httpx.Response:
        """One call to a route the contract names."""
        route = self.settings.routes[operation]
        with self.http() as client:
            return client.request(
                route.method,
                route.path.replace("{api_key_ref}", quote(ref, safe="")),
                headers={"x-api-key": self.api_key.get_secret_value()},
                json=body,
            )

    def stored_keys(self) -> tuple[list[ModelStoredKey], bool]:
        """The keys in use, newest first, and whether this server lists their models."""
        try:
            response = self.request("list_keys")
        except httpx.HTTPError:
            raise CloudNotUsableError(EnumCloudSyncWhy.NO_ANSWER) from None
        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise CloudNotUsableError(EnumCloudSyncWhy.CLOUD_KEY_REFUSED)
        try:
            rows = _ROWS.validate_json(response.content)
        except ValidationError:
            raise CloudNotUsableError(EnumCloudSyncWhy.CLOUD_PROBLEM) from None
        active = [row for row in rows if row.revoked_at is None]
        active.sort(key=lambda row: row.created_at, reverse=True)
        return active, all("models" in row.model_fields_set for row in rows)

    def look_for(self, seen: Callable[[ModelStoredKey], bool]) -> ModelStoredKey | None:
        """The key that shows a write arrived; the cloud's list can lag behind it."""
        for _ in range(self.settings.read_back_tries):
            time.sleep(self.settings.read_back_wait_seconds)
            try:
                rows, _models_there = self.stored_keys()
            except CloudNotUsableError:
                continue
            found = next((row for row in rows if seen(row)), None)
            if found is not None:
                return found
        return None


def ended(
    request: ModelCloudProviderKeySaveRequest | ModelCloudProviderModelsChangeRequest,
    status: EnumCloudSyncStatus,
    why: EnumCloudSyncWhy | None = None,
    **known: Any,
) -> ModelCloudSyncResult:
    """How one write ended."""
    return ModelCloudSyncResult(
        environment=request.environment.name,
        provider=request.provider,
        status=status,
        why=why,
        **known,
    )


class CloudProviderSessions:
    """Opens a session when cloud work may start here; reads this computer only."""

    def __init__(
        self,
        signed_in: Callable[[str], bool],
        settings: ModelCloudProviderSyncSettings,
    ) -> None:
        self._signed_in = signed_in
        self._settings = settings

    def open(self, environment: ModelCloudEnvironment) -> CloudProviderSession:
        """Raises CloudNotUsableError, with nothing sent, when it may not."""
        if not self._settings.enabled:
            raise CloudNotUsableError(EnumCloudSyncWhy.TURNED_OFF)
        if only_own_models():
            raise CloudNotUsableError(EnumCloudSyncWhy.KEPT_HERE)
        if not self._signed_in(environment.name):
            raise CloudNotUsableError(EnumCloudSyncWhy.SIGNED_OUT)
        try:
            saved = StoreGatewayCredential(
                onex_home=user_config_path().parent
            ).load_read_credential()
        except ModelOnexError:
            raise CloudNotUsableError(EnumCloudSyncWhy.NO_CLOUD_KEY) from None
        if not isinstance(saved, ModelGatewayApiKeyCredential):
            raise CloudNotUsableError(EnumCloudSyncWhy.NO_CLOUD_KEY)
        if saved.base_url.rstrip("/") != environment.gateway.rstrip("/"):
            raise CloudNotUsableError(EnumCloudSyncWhy.OTHER_ENVIRONMENT)
        return CloudProviderSession(environment, saved, self._settings)


def create_cloud_provider_container(
    signed_in: Callable[[str], bool],
    settings: ModelCloudProviderSyncSettings | None = None,
) -> ModelONEXContainer:
    """``signed_in`` tells whether a person is signed in to the named environment. The
    sign-in belongs to another node, so the command that builds this passes it in."""
    container = ModelONEXContainer()
    run_coro_sync(
        container.service_registry.register_instance(
            interface=CloudProviderSessions,
            instance=CloudProviderSessions(
                signed_in, settings or ModelCloudProviderSyncSettings.model_validate({})
            ),
        )
    )
    return container


class HandlerCloudProviderList:
    """Reads the environment's key list; it never holds a key."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelCloudProviderListRequest
    ) -> ModelCloudProviderListResult:
        """The providers here first, then those only in the cloud. A list that was not
        read leaves ``in_cloud`` open: it never says that a provider is only here."""
        why: EnumCloudSyncWhy | None = None
        rows: list[ModelStoredKey] = []
        models_there = True
        team = None
        sessions = self._container.get_service(CloudProviderSessions)
        try:
            session = sessions.open(request.environment)
            rows, models_there = session.stored_keys()
            team = session.team
        except CloudNotUsableError as error:
            why = error.why
        newest: dict[str, ModelStoredKey] = {}
        for row in rows:
            newest.setdefault(row.provider, row)
        providers = []
        for provider in dict.fromkeys((*request.here, *newest)):
            stored = newest.get(provider)
            providers.append(
                ModelCloudProvider(
                    provider=provider,
                    here=provider in request.here,
                    in_cloud=None if why else stored is not None,
                    models=tuple(stored.models or ()) if stored else (),
                    api_key_ref=stored.api_key_ref if stored else None,
                    version=stored.version if stored else None,
                )
            )
        return ModelCloudProviderListResult(
            environment=request.environment.name,
            team=team,
            providers=tuple(providers),
            why=why,
            models_there=models_there,
        )


class HandlerCloudProviderKeySave:
    """The key is sent once, in the body of one request, by the client that
    `onex secret register-tenant-key` uses. It goes into no log and no result."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelCloudProviderKeySaveRequest) -> ModelCloudSyncResult:
        """Without an answer the list is read back; the key is never sent again."""
        not_done = EnumCloudSyncStatus.NOT_DONE
        key = request.key.get_secret_value().strip()
        sessions = self._container.get_service(CloudProviderSessions)
        try:
            session = sessions.open(request.environment)
            yes = ModelCloudKeyYes(
                provider=request.provider,
                environment=request.environment.name,
                team=session.team,
            )
            if request.yes != yes:
                raise CloudNotUsableError(EnumCloudSyncWhy.NO_YES)
            if not key:
                raise CloudNotUsableError(EnumCloudSyncWhy.NO_KEY)
            if request.provider in session.settings.address_providers:
                raise CloudNotUsableError(EnumCloudSyncWhy.NEEDS_ADDRESS)
            # Read first: afterwards only a key that was not there proves the save.
            before = {row.api_key_ref for row in session.stored_keys()[0]}
        except CloudNotUsableError as error:
            return ended(request, not_done, error.why)

        status, said = self._send(session, request, key)
        if status == httpx.codes.CREATED and not said:
            return ended(request, EnumCloudSyncStatus.DONE)
        if status == httpx.codes.UNAUTHORIZED:
            return ended(request, not_done, EnumCloudSyncWhy.CLOUD_KEY_REFUSED)
        if status in _NO_ROUTE:
            return ended(request, not_done, EnumCloudSyncWhy.NOT_THERE_YET)
        if status is not None and httpx.codes.is_client_error(status):
            return ended(request, not_done, EnumCloudSyncWhy.REFUSED, detail=said)
        stored = session.look_for(
            lambda row: (
                row.provider == request.provider and row.api_key_ref not in before
            )
        )
        if stored is None:
            unknown = EnumCloudSyncStatus.NOT_KNOWN
            return ended(request, unknown, EnumCloudSyncWhy.NO_ANSWER)
        return ended(request, EnumCloudSyncStatus.DONE)

    def _send(
        self,
        session: CloudProviderSession,
        request: ModelCloudProviderKeySaveRequest,
        key: str,
    ) -> tuple[int | None, str]:
        """The answer's status, None without one, and what went wrong, without the key."""
        statuses: list[int] = []
        said = ""
        with session.http() as client:
            client.event_hooks = {
                "response": [lambda response: statuses.append(response.status_code)]
            }
            try:
                register_through_gateway(
                    base_url=session.environment.gateway,
                    api_key=session.api_key,
                    value=key,
                    provider=request.provider,
                    name=request.provider,
                    models=list(request.models) or None,
                    http_client=client,
                )
            except GatewayKeyRegistrationError as error:
                said = str(error).replace(key, "[key]")
            except ValueError:  # a 201 whose body is not JSON
                said = "unreadable"
        return (statuses[-1] if statuses else None), said


class HandlerCloudProviderModelsChange:
    """Sends the whole ordered list with the version it was read at, once."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelCloudProviderModelsChangeRequest
    ) -> ModelCloudSyncResult:
        """A stale version changes nothing; without an answer the list is read back."""
        done, not_done = EnumCloudSyncStatus.DONE, EnumCloudSyncStatus.NOT_DONE
        models = list(request.models)
        sessions = self._container.get_service(CloudProviderSessions)
        try:
            session = sessions.open(request.environment)
        except CloudNotUsableError as error:
            return ended(request, not_done, error.why)
        body = {"models": models, "expected_version": request.expected_version}
        try:
            response = session.request(
                "change_models", ref=request.api_key_ref, body=body
            )
        except httpx.HTTPError:
            status, answer = None, {}
        else:
            status, answer = response.status_code, _answer(response)
        if status == httpx.codes.OK and isinstance(answer.get("version"), int):
            return ended(request, done, version=answer["version"])
        detail = answer.get("detail")
        said = str(detail.get("message") if isinstance(detail, dict) else detail)
        if status == httpx.codes.CONFLICT:
            return ended(request, not_done, EnumCloudSyncWhy.CHANGED_ELSEWHERE)
        if status == httpx.codes.UNAUTHORIZED:
            return ended(request, not_done, EnumCloudSyncWhy.CLOUD_KEY_REFUSED)
        if status == httpx.codes.NOT_FOUND and said == _KEY_GONE:
            return ended(request, not_done, EnumCloudSyncWhy.GONE)
        if status in _NO_ROUTE:
            return ended(request, not_done, EnumCloudSyncWhy.NOT_THERE_YET)
        if status is not None and httpx.codes.is_client_error(status):
            return ended(request, not_done, EnumCloudSyncWhy.REFUSED, detail=said)
        stored = session.look_for(
            lambda row: (
                row.api_key_ref == request.api_key_ref
                and row.models == models
                and row.version != request.expected_version
            )
        )
        if stored is None:
            unknown = EnumCloudSyncStatus.NOT_KNOWN
            return ended(request, unknown, EnumCloudSyncWhy.NO_ANSWER)
        return ended(request, done, version=stored.version)


def _answer(response: httpx.Response) -> dict[str, Any]:
    try:
        answer = response.json()
    except ValueError:
        return {}
    return answer if isinstance(answer, dict) else {}
