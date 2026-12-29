# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The providers of the cloud environment in use (OMN-28737): their list, one key saved after
the person's yes, and the models of a saved key.

Every request goes to a route the contract names, at the address onex_environments.yaml gives
the environment. A key is sent once and goes into no log and no result."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx
import yaml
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
from omnimarket.nodes.node_cloud_provider_sync_effect.models.enum_cloud_sync import (
    EnumCloudSyncStatus,
    EnumCloudSyncWhy,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.models.model_cloud_provider_sync import (
    ModelCloudProvider,
    ModelCloudProviderKeySaveRequest,
    ModelCloudProviderListRequest,
    ModelCloudProviderListResult,
    ModelCloudProviderModelsChangeRequest,
    ModelCloudProviderSyncSettings,
    ModelCloudSyncResult,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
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
    #: What the save called it; the web page sends a name of its own.
    name: str | None = None
    provider: str
    created_at: datetime
    revoked_at: datetime | None = None
    models: list[str] | None = None
    version: int | None = None

    @property
    def lists_models(self) -> bool:
        """False on a server from before the list had them."""
        return "models" in self.model_fields_set

    @property
    def in_use(self) -> bool:
        return self.revoked_at is None


_ROWS = TypeAdapter(list[ModelStoredKey])


class CloudProviderSession:
    """The environment in use, with the cloud key read once: a change of environment or
    team in another window cannot turn a request already begun."""

    def __init__(
        self,
        gateway: str,
        cloud_key: ModelGatewayApiKeyCredential,
        settings: ModelCloudProviderSyncSettings,
    ) -> None:
        self.gateway = gateway
        self.api_key = cloud_key.api_key
        self.team = cloud_key.tenant_slug
        self.settings = settings

    def http(self) -> httpx.Client:
        """A redirect is not followed: it would take the key to another address."""
        return httpx.Client(
            base_url=self.gateway,
            timeout=self.settings.timeout_seconds,
            follow_redirects=False,
        )

    def request(
        self,
        operation: str,
        *,
        ref: str = "",
        body: object = None,
        save_id: str | None = None,
    ) -> httpx.Response:
        """One call to a route the contract names. Text that cannot be written into a
        request, such as a key with a broken character, is refused with nothing sent."""
        route = self.settings.routes[operation]
        headers = {"x-api-key": self.api_key.get_secret_value()}
        if save_id is not None:
            headers["Idempotency-Key"] = save_id
        with self.http() as client:
            try:
                request = client.build_request(
                    route.method,
                    route.path.replace("{api_key_ref}", quote(ref, safe="")),
                    headers=headers,
                    json=body,
                )
            except ValueError:
                raise CloudNotUsableError(EnumCloudSyncWhy.REFUSED) from None
            return client.send(request)

    def write(
        self, operation: str, body: object, *, ref: str = "", save_id: str | None = None
    ) -> tuple[int | None, dict[str, Any]]:
        """One write, sent once: the answer's status and body, None without an answer."""
        try:
            response = self.request(operation, ref=ref, body=body, save_id=save_id)
        except httpx.HTTPError:
            return None, {}
        try:
            answer = response.json()
        except ValueError:
            answer = {}
        return response.status_code, answer if isinstance(answer, dict) else {}

    def stored_keys(self) -> list[ModelStoredKey]:
        """The account's keys, newest first, with those that are no longer in use."""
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
        return sorted(rows, key=lambda row: row.created_at, reverse=True)

    def look_for(self, seen: Callable[[ModelStoredKey], bool]) -> ModelStoredKey | None:
        """The key in use that shows a write arrived; the cloud's list can lag behind it."""
        for _ in range(self.settings.read_back_tries):
            time.sleep(self.settings.read_back_wait_seconds)
            try:
                rows = self.stored_keys()
            except CloudNotUsableError:
                continue
            found = next((row for row in rows if row.in_use and seen(row)), None)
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
        environment=request.environment,
        provider=request.provider,
        status=status,
        why=why,
        **known,
    )


def reason(answer: dict[str, Any]) -> str:
    """The server's own words for a refusal: a text, the message of a typed refusal, or the
    first entry of its check of the body. Empty when it gives none."""
    detail = answer.get("detail")
    if isinstance(detail, list) and detail:
        detail = detail[0]
    if isinstance(detail, dict):
        detail = detail.get("message", detail.get("msg"))
    return detail if isinstance(detail, str) else ""


def gateway_of(environment: str) -> str:
    """The address of the named environment, from the file that `onex login` reads."""
    try:
        _default, environments = load_sign_in_environments()
        return environments[environment].gateway
    except (ModelOnexError, KeyError):
        raise CloudNotUsableError(EnumCloudSyncWhy.UNKNOWN_ENVIRONMENT) from None


class CloudProviderSessions:
    """Opens a session when cloud work may start here; reads this computer only."""

    def __init__(
        self,
        signed_in: Callable[[str], bool],
        settings: ModelCloudProviderSyncSettings,
    ) -> None:
        self._signed_in = signed_in
        self._settings = settings

    def open(self, environment: str) -> CloudProviderSession:
        """Raises CloudNotUsableError, with nothing sent, when it may not."""
        if not self._settings.enabled:
            raise CloudNotUsableError(EnumCloudSyncWhy.TURNED_OFF)
        if only_own_models():
            raise CloudNotUsableError(EnumCloudSyncWhy.KEPT_HERE)
        gateway = gateway_of(environment)
        if not self._signed_in(environment):
            raise CloudNotUsableError(EnumCloudSyncWhy.SIGNED_OUT)
        try:
            saved = StoreGatewayCredential(
                onex_home=user_config_path().parent
            ).load_read_credential()
        except (ModelOnexError, OSError, ValueError, yaml.YAMLError):
            # Nothing saved, or a file that cannot be read: a folder, not text, not YAML.
            raise CloudNotUsableError(EnumCloudSyncWhy.NO_CLOUD_KEY) from None
        if not isinstance(saved, ModelGatewayApiKeyCredential):
            raise CloudNotUsableError(EnumCloudSyncWhy.NO_CLOUD_KEY)
        if saved.base_url.rstrip("/") != gateway.rstrip("/"):
            raise CloudNotUsableError(EnumCloudSyncWhy.OTHER_ENVIRONMENT)
        return CloudProviderSession(gateway, saved, self._settings)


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
        team = None
        sessions = self._container.get_service(CloudProviderSessions)
        try:
            session = sessions.open(request.environment)
            rows = session.stored_keys()
            team = session.team
        except CloudNotUsableError as error:
            why = error.why
        newest: dict[str, ModelStoredKey] = {}
        for row in rows:
            if row.in_use:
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
            environment=request.environment,
            team=team,
            providers=tuple(providers),
            why=why,
            models_there=all(row.lists_models for row in rows) if rows else None,
        )


class HandlerCloudProviderKeySave:
    """The key is sent once, in the body of one request. It goes into no log and no result.

    A save should retire the account's earlier key of that provider. When the list does not show
    that key yet, both stay active, a disconnect of one leaves the other in use, and nobody is
    told. When the list shows it just after it was read here, it is retired without a word. On a
    server of 8 December tasks go to both active keys if their names differ. The node cannot
    prevent this: the list lags a few seconds, and the route takes no condition.
    """

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelCloudProviderKeySaveRequest) -> ModelCloudSyncResult:
        """Without an answer the list is read back; the key is never sent again.

        The save has a name of its own, made from the yes, so the list tells this key from
        every other. A yes whose key is in the list sends nothing more. When the list does not
        show it yet, a second try sends it again: the save id lets the server of dev keep one
        key; a server of 8 December does not read it and can keep the same key twice, both active.

        Known limit: a server that cannot record a key it stored revokes it and answers 503. When
        the list shows that key before it shows the revoke, the answer here is done."""
        done, not_done = EnumCloudSyncStatus.DONE, EnumCloudSyncStatus.NOT_DONE
        key = request.key.get_secret_value().strip()
        yes = request.yes
        sessions = self._container.get_service(CloudProviderSessions)
        try:
            session = sessions.open(request.environment)
            if not key:
                raise CloudNotUsableError(EnumCloudSyncWhy.NO_KEY)
            if (
                yes is None
                or yes.provider != request.provider
                or yes.environment != request.environment
                or yes.team != session.team
                or yes.key != request.key
            ):
                raise CloudNotUsableError(EnumCloudSyncWhy.NO_YES)
            if request.provider in session.settings.address_providers:
                raise CloudNotUsableError(EnumCloudSyncWhy.NEEDS_ADDRESS)
            name = f"{request.provider} {yes.id[:8]}"
            rows = session.stored_keys()
            if any(row.name == name and row.in_use for row in rows):
                return ended(request, done)
            now = next(
                (
                    r.api_key_ref
                    for r in rows
                    if r.provider == yes.provider and r.in_use
                ),
                None,
            )
            used = any(row.name == name for row in rows)
            if used or now != yes.replaces:
                raise CloudNotUsableError(EnumCloudSyncWhy.NO_YES)
            body: dict[str, Any] = {
                "name": name,
                "provider": request.provider,
                "key_value": key,
            }
            if request.models:
                body["models"] = list(request.models)
            status, answer = session.write("save_key", body, save_id=yes.id)
        except CloudNotUsableError as error:
            return ended(request, not_done, error.why)

        if status == httpx.codes.CREATED and answer.get("api_key_ref"):
            return ended(request, done)
        if status == httpx.codes.UNAUTHORIZED:
            return ended(request, not_done, EnumCloudSyncWhy.CLOUD_KEY_REFUSED)
        if status in _NO_ROUTE:
            return ended(request, not_done, EnumCloudSyncWhy.NOT_THERE_YET)
        if status is not None and httpx.codes.is_client_error(status):
            said = reason(answer).replace(key, "[key]")
            return ended(request, not_done, EnumCloudSyncWhy.REFUSED, detail=said)
        if session.look_for(lambda row: row.name == name) is None:
            unknown = EnumCloudSyncStatus.NOT_KNOWN
            return ended(request, unknown, EnumCloudSyncWhy.NO_ANSWER)
        return ended(request, done)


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
        body = {"models": models, "expected_version": request.expected_version}
        try:
            session = sessions.open(request.environment)
            status, answer = session.write(
                "change_models", body, ref=request.api_key_ref
            )
        except CloudNotUsableError as error:
            return ended(request, not_done, error.why)
        if status == httpx.codes.OK and isinstance(answer.get("version"), int):
            return ended(request, done, version=answer["version"])
        said = reason(answer)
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
