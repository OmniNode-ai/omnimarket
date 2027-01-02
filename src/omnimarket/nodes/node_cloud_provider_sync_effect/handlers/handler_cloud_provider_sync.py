# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The providers of the cloud environment in use (OMN-28737): their list, one key saved after
the person's yes, and the models of a saved key; and what the onex CLI and the onex TUI both say
and ask about them.

Every request goes to a route the contract names, at the address onex_environments.yaml gives
the environment. A key is sent once and goes into no log and no result."""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import secrets
import sys
import tempfile
import time
import traceback
from collections.abc import Callable, Container
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Final, Literal, NoReturn
from urllib.parse import quote
from uuid import UUID

import click
import httpx
import yaml
from omnibase_core.cli.cli_user_config import user_config_path
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync
from omnibase_infra.errors import InfraUnavailableError
from omnibase_infra.gateway.client.gateway_identity_verifier import (
    GatewayIdentityVerifier,
)
from omnibase_infra.gateway.client.gateway_transport_httpx import (
    GatewayHttpResponse,
)
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from omnibase_infra.gateway.models.model_gateway_api_key import (
    ModelGatewayApiKeyCredential,
)
from omnibase_infra.gateway.models.model_gateway_identity import ModelGatewayIdentity
from pydantic import (
    AfterValidator,
    BaseModel,
    SecretStr,
    TypeAdapter,
    ValidationError,
)

from omnimarket.handlers import cli_failure
from omnimarket.handlers import openai_compatible_endpoint as model_endpoints
from omnimarket.handlers.flock_wait import wait_for_flock
from omnimarket.handlers.model_provider_labels import (
    LABEL_WIDTH,
    MODEL_LABELS,
    RETIRED_PROVIDERS,
    ModelProviderChoice,
    offered_providers,
)
from omnimarket.handlers.model_scope_record import only_own_models
from omnimarket.handlers.models_add_flow import KeyKeptExit, say_last_test
from omnimarket.handlers.models_list_ladder import ladder_option, model_json
from omnimarket.handlers.models_only_command import listed as listed_here
from omnimarket.handlers.models_only_command import models_text
from omnimarket.handlers.private_files import private_append
from omnimarket.handlers.routing.byok_model_discovery import discover_byok_model_sync
from omnimarket.handlers.secret_group_options import model_verbose
from omnimarket.inference import local_byok_credential_adapter as credential_store
from omnimarket.models.cloud_provider_sync.enum_cloud_sync import (
    CLOUD_ANSWERS,
    EnumCloudOrderState,
    EnumCloudSyncStatus,
    EnumCloudSyncWhy,
)
from omnimarket.models.cloud_provider_sync.model_cloud_key_offer import (
    ModelCloudKeyAnswer,
    ModelCloudKeyAnswered,
    ModelCloudKeyOffer,
    ModelCloudKeyOfferRequest,
    ModelCloudProviderPlace,
    ModelCloudProviderPlaces,
)
from omnimarket.models.cloud_provider_sync.model_cloud_part import (
    AS_DATA,
    AS_DATA_FOR,
    ModelCloudPart,
)
from omnimarket.models.cloud_provider_sync.model_cloud_provider_sync import (
    ModelCloudKeyYes,
    ModelCloudProvider,
    ModelCloudProviderKeySaveRequest,
    ModelCloudProviderListRequest,
    ModelCloudProviderListResult,
    ModelCloudProviderModelsChangeRequest,
    ModelCloudProviderSyncSettings,
    ModelCloudSyncResult,
)
from omnimarket.models.model_model_setup_request import (
    ModelModelSetupRequest,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.models.model_cloud_model_order import (
    ModelCloudModelOrder,
    ModelCloudModelOrderRequest,
)
from omnimarket.nodes.node_model_setup_effect.cli_local_pick import offered_rows
from omnimarket.nodes.node_onex_setup_effect.cli_choices import stored_key
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    cloud_key_page,
    run_environment,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    FLAG_OFF_PROD,
    badge_for,
    sign_in_command,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)

__all__ = [
    "HandlerCloudKeyAnswers",
    "HandlerCloudKeyOffer",
    "HandlerCloudModelOrder",
    "HandlerCloudProviderKeySave",
    "HandlerCloudProviderList",
    "HandlerCloudProviderModelsChange",
    "HandlerCloudProviderWords",
    "HandlerModelsCloudCommand",
    "cloud_command",
    "cloud_container_here",
    "cloud_follows",
    "cloud_key_offers",
    "cloud_model_orders",
    "cloud_name",
    "cloud_places_now",
    "create_cloud_provider_container",
    "ended_words",
    "list_command",
    "offer_after_test",
    "saved_cloud_key",
    "say_not_sent",
    "stopped_words",
    "why_words",
    "with_cloud_order",
]

#: No such route: a server from before provider keys came over the gateway.
_NO_ROUTE = (httpx.codes.NOT_FOUND, httpx.codes.METHOD_NOT_ALLOWED)
#: What the server says for a key that is not there; an unknown route says something else.
_KEY_GONE = "inference credential not found"


def surely_refused(status: int | None) -> bool:
    """Whether the server says that it did nothing. Its own time limit, 408, does not say so."""
    return (
        status is not None
        and httpx.codes.is_client_error(status)
        and status != httpx.codes.REQUEST_TIMEOUT
    )


def unclear(status: int | None) -> EnumCloudSyncWhy:
    """Why nobody knows how a write ended: nothing came back, or an answer that does not say."""
    if status is None:
        return EnumCloudSyncWhy.NO_ANSWER
    return EnumCloudSyncWhy.CLOUD_PROBLEM


def in_utc(when: datetime) -> datetime:
    """A time without a zone is UTC, so that all can be compared."""
    return when if when.tzinfo else when.replace(tzinfo=UTC)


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
    created_at: Annotated[datetime, AfterValidator(in_utc)]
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
    cloud key in another window cannot turn a request already begun."""

    def __init__(
        self,
        gateway: str,
        cloud_key: ModelGatewayApiKeyCredential,
        settings: ModelCloudProviderSyncSettings,
    ) -> None:
        self.gateway = gateway
        self.cloud_key = cloud_key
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
        headers = {"x-api-key": self.cloud_key.api_key.get_secret_value()}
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

    def account(self) -> ModelGatewayIdentity:
        """Whose cloud key this is, as the cloud says. The name saved beside the key is not
        asked: it can be one that a person typed."""
        asked = WhoamiTransport(self)
        verifier = GatewayIdentityVerifier(transport=asked, credential=self.cloud_key)
        try:
            return run_coro_sync(verifier.verify())
        except ModelOnexError:
            raise CloudNotUsableError(asked.why) from None

    def stored_keys(self) -> list[ModelStoredKey]:
        """The account's keys, newest first, with those that are no longer in use."""
        try:
            response = self.request("list_keys")
        except httpx.HTTPError:
            raise CloudNotUsableError(EnumCloudSyncWhy.NO_ANSWER) from None
        if response.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
            raise CloudNotUsableError(EnumCloudSyncWhy.CLOUD_KEY_REFUSED)
        if response.status_code != httpx.codes.OK:  # whatever its body looks like
            raise CloudNotUsableError(EnumCloudSyncWhy.CLOUD_PROBLEM)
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


class WhoamiTransport:
    """The verifier's one request, sent like every other of the session. It keeps why there was no
    name: the verifier says it in words that belong to another command."""

    def __init__(self, session: CloudProviderSession) -> None:
        self._session = session
        self.why = EnumCloudSyncWhy.CLOUD_PROBLEM

    async def get(
        self,
        url: str,
        timeout: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> GatewayHttpResponse:
        try:
            response = self._session.request("whoami")
        except httpx.HTTPError:
            self.why = EnumCloudSyncWhy.NO_ANSWER
            raise InfraUnavailableError("the cloud did not answer") from None
        if response.status_code == httpx.codes.UNAUTHORIZED:
            self.why = EnumCloudSyncWhy.CLOUD_KEY_REFUSED
        elif response.status_code in (*_NO_ROUTE, httpx.codes.FORBIDDEN):
            self.why = EnumCloudSyncWhy.ACCOUNT_NOT_TOLD
        return GatewayHttpResponse(response.status_code, response.text)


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
        #: How long one onex waits for another that writes to the same small file.
        self.keep_wait_seconds = settings.keep_wait_seconds

    def open(self, environment: str, *, soon: bool = False) -> CloudProviderSession:
        """Raises CloudNotUsableError, with nothing sent, when it may not. ``soon`` gives
        each request only the few seconds that a person waits."""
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
        settings = self._settings
        if soon:
            short = {"timeout_seconds": settings.show_timeout_seconds}
            settings = settings.model_copy(update=short)
        return CloudProviderSession(gateway, saved, settings)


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
    for handler in (
        HandlerCloudProviderList,
        HandlerCloudProviderKeySave,
        HandlerCloudProviderModelsChange,
        HandlerCloudProviderWords,
        HandlerCloudKeyAnswers,
        HandlerCloudKeyOffer,
        HandlerCloudModelOrder,
    ):
        run_coro_sync(
            container.service_registry.register_instance(
                interface=handler, instance=handler(container)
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
        read leaves ``in_cloud`` open: it never says that a provider is only here. A list
        whose account the cloud does not name is still a list."""
        why: EnumCloudSyncWhy | None = None
        account_why: EnumCloudSyncWhy | None = None
        rows: list[ModelStoredKey] = []
        account: ModelGatewayIdentity | None = None
        sessions = self._container.get_service(CloudProviderSessions)
        try:
            session = sessions.open(request.environment, soon=request.soon)
            rows = session.stored_keys()
        except CloudNotUsableError as error:
            why = error.why
        else:
            try:
                account = session.account()
            except CloudNotUsableError as error:
                account_why = error.why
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
            team=account.tenant_slug if account else None,
            team_id=account.tenant_id if account else None,
            providers=tuple(providers),
            why=why,
            account_why=account_why,
            models_there=all(row.lists_models for row in rows) if rows else None,
        )


class HandlerCloudProviderKeySave:
    """The key is sent once, in the body of one request. It goes into no log and no result.

    A save retires the account's earlier key of that provider. A key that came just after the
    list was read here is retired without a word: the route takes no condition. A server without
    a record of its own, such as that of 8 December, retires only what its list shows, which lags
    a few seconds: after two saves close together both keys stay active, tasks go to both, and a
    disconnect of one leaves the other in use.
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
            # Last, with the cloud key that sends the save: it decides which account gets the key.
            if session.account().tenant_id != yes.team_id:
                raise CloudNotUsableError(EnumCloudSyncWhy.NO_YES)
            status, answer = session.write("save_key", body, save_id=yes.id)
        except CloudNotUsableError as error:
            return ended(request, not_done, error.why)

        if status == httpx.codes.CREATED and answer.get("api_key_ref"):
            return ended(request, done)
        if status == httpx.codes.UNAUTHORIZED:
            return ended(request, not_done, EnumCloudSyncWhy.CLOUD_KEY_REFUSED)
        if status in _NO_ROUTE:
            return ended(request, not_done, EnumCloudSyncWhy.NOT_THERE_YET)
        if surely_refused(status):
            said = reason(answer).replace(key, "[key]")
            return ended(request, not_done, EnumCloudSyncWhy.REFUSED, detail=said)
        if session.look_for(lambda row: row.name == name) is None:
            return ended(request, EnumCloudSyncStatus.NOT_KNOWN, unclear(status))
        return ended(request, done)


class HandlerCloudProviderModelsChange:
    """Sends the whole ordered list with the version it was read at, once."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelCloudProviderModelsChangeRequest
    ) -> ModelCloudSyncResult:
        """A stale version changes nothing; without an answer the list is read back. Someone
        else may have sent the same list first: then both sides are the same all the same."""
        done, not_done = EnumCloudSyncStatus.DONE, EnumCloudSyncStatus.NOT_DONE
        models = list(request.models)
        sessions = self._container.get_service(CloudProviderSessions)
        body = {"models": models, "expected_version": request.expected_version}

        def arrived(row: ModelStoredKey) -> bool:
            return (
                row.in_use
                and row.api_key_ref == request.api_key_ref
                and row.models == models
                and row.version != request.expected_version
            )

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
            try:
                rows = session.stored_keys()
            except CloudNotUsableError as error:  # nobody knows what is there now
                return ended(request, EnumCloudSyncStatus.NOT_KNOWN, error.why)
            for row in rows:
                if arrived(row):
                    return ended(request, done, version=row.version)
            return ended(request, not_done, EnumCloudSyncWhy.CHANGED_ELSEWHERE)
        if status == httpx.codes.UNAUTHORIZED:
            return ended(request, not_done, EnumCloudSyncWhy.CLOUD_KEY_REFUSED)
        if status == httpx.codes.NOT_FOUND and said == _KEY_GONE:
            return ended(request, not_done, EnumCloudSyncWhy.GONE)
        if status in _NO_ROUTE:
            return ended(request, not_done, EnumCloudSyncWhy.NOT_THERE_YET)
        if surely_refused(status):
            return ended(request, not_done, EnumCloudSyncWhy.REFUSED, detail=said)
        stored = session.look_for(arrived)
        if stored is None:
            return ended(request, EnumCloudSyncStatus.NOT_KNOWN, unclear(status))
        return ended(request, done, version=stored.version)


NOTHING_SENT: Final = "Nothing was sent."
#: Marks, for the rest of one command, that the cloud is left alone: a person said no, or was told
#: that it could not be asked.
_SAID_NO: Final = "omnimarket.cloud.said_no"
_NOT_COMPARED: Final = (
    "Your change is saved here. onex could not compare it with your cloud."
)
#: What the cloud part may end in without a word about it from the command: also a library that
#: ends the program. Ctrl-C stays the person's.
_ANY_ERROR: Final = (Exception, SystemExit)


def _log_problem() -> None:
    """Keep the error being handled for support. The person reads one plain line instead."""
    cli_failure.log_detail("onex models, the cloud part", traceback.format_exc())


#: ``{cloud}`` is the environment's name for people, ``{login}`` and ``{key}`` the commands
#: that sign in there and save its cloud key, ``{page}`` where that key is made.
_WHY: Final[dict[EnumCloudSyncWhy, str]] = {
    EnumCloudSyncWhy.TURNED_OFF: "Provider keys in the cloud are turned off in this version of onex.",
    EnumCloudSyncWhy.KEPT_HERE: (
        "Only your own models may get a task now, so onex does not use the cloud. "
        "Run: onex models only --clear"
    ),
    EnumCloudSyncWhy.UNKNOWN_ENVIRONMENT: "onex does not know the address of {cloud}.",
    EnumCloudSyncWhy.SIGNED_OUT: "You are not signed in to {cloud}. Run: {login}",
    EnumCloudSyncWhy.NO_CLOUD_KEY: (
        "{cloud} needs a cloud key. Run: {key} and paste one from {page}."
    ),
    EnumCloudSyncWhy.OTHER_ENVIRONMENT: (
        "Your saved cloud key is not for {cloud}. Run: {key} and paste one from {page}."
    ),
    EnumCloudSyncWhy.NO_YES: (
        "Your cloud account or its keys changed while onex asked. Run the command again."
    ),
    EnumCloudSyncWhy.ACCOUNT_NOT_TOLD: (
        "{cloud} does not tell onex whose account your cloud key is for."
    ),
    EnumCloudSyncWhy.NO_KEY: "There is no key to send.",
    EnumCloudSyncWhy.NEEDS_ADDRESS: (
        "{cloud} does not take your own server's address. Use this server from onex."
    ),
    EnumCloudSyncWhy.CLOUD_KEY_REFUSED: (
        "{cloud} did not accept your cloud key. Run: {key} and paste a new one from {page}."
    ),
    EnumCloudSyncWhy.CLOUD_PROBLEM: "{cloud} had a problem. Try again in a few minutes.",
    EnumCloudSyncWhy.NO_ANSWER: "{cloud} did not answer. Try again in a few minutes.",
    EnumCloudSyncWhy.NOT_THERE_YET: "{cloud} cannot do this yet.",
    EnumCloudSyncWhy.REFUSED: "{cloud} did not take it.",
    EnumCloudSyncWhy.CHANGED_ELSEWHERE: "The models changed somewhere else at the same time.",
    EnumCloudSyncWhy.GONE: "The key is no longer in {cloud}.",
}


#: The cloud can give these answers to the key itself. Every other reason for "not done" is from
#: before the save.
_TO_THE_KEY: Final = frozenset(
    {
        EnumCloudSyncWhy.CLOUD_KEY_REFUSED,
        EnumCloudSyncWhy.NOT_THERE_YET,
        EnumCloudSyncWhy.REFUSED,
    }
)


def cloud_name(environment: str) -> str:
    """``cloud dev`` or ``cloud staging``; ``OmniNode Cloud`` for customers."""
    return f"cloud {environment}" if badge_for(environment) else "OmniNode Cloud"


def start(words: str) -> str:
    """``words`` as the start of a sentence."""
    return words[:1].upper() + words[1:]


def provider_label(provider: str) -> str:
    return MODEL_LABELS.get(provider, provider)


def _onex(environment: str) -> str:
    """The start of a command for this environment."""
    return f"onex{FLAG_OFF_PROD.get(environment, '')}"


def _look(environment: str) -> str:
    """The command that shows whether a key is there."""
    return f"{_onex(environment)} models cloud"


def why_words(why: EnumCloudSyncWhy, environment: str) -> str:
    """The reason, with the command that helps in this environment."""
    return start(
        _WHY[why].format(
            cloud=cloud_name(environment),
            login=sign_in_command(environment),
            key=f"{_onex(environment)} cloud login --api-key-stdin",
            page=cloud_key_page(),
        )
    )


def _place(row: ModelCloudProvider, environment: str) -> str:
    """Where one provider is, with its cloud models in the order they are tried."""
    cloud = cloud_name(environment)
    if row.in_cloud is None:  # the list was not read: never "only here"
        return "on this computer"
    if not row.in_cloud:
        return "only on this computer"
    where = f"on this computer and in {cloud}" if row.here else f"only in {cloud}"
    models = f" [cloud models: {', '.join(row.models)}]" if row.models else ""
    return where + models


def _differs(row: ModelCloudProvider, environment: str, *, account_told: bool) -> str:
    """The models here, when the cloud lists others or in another order. The command is not
    named when it would stop, because the cloud does not name the account."""
    here = _models_here(row.provider) if row.here and row.models else ()
    if not here or here == row.models:
        return ""
    how = f" To use one list: {_look(environment)} order {row.provider}"
    return f"On this computer: {', '.join(here)}.{how if account_told else ''}"


def question(environment: str) -> str:
    return f"Use this key in {cloud_name(environment)} too?"


#: onex saves with a cloud key, which names no person, and the cloud gives a key back only to
#: the person who saved it.
_NOT_FETCHED: Final = (
    "Your other computers cannot fetch this key from the cloud. To use it there too, save it "
    "on the Provider API Keys page of the web app."
)


def question_facts(
    provider: str,
    environment: str,
    team: str,
    *,
    replaces: bool,
    open_save: bool = False,
    agreed: bool = False,
) -> tuple[str, ...]:
    """What a yes means, before it is asked for or, when ``agreed``, before the key is sent."""
    label, cloud = provider_label(provider), cloud_name(environment)
    earlier = (
        "An earlier try to save this key there ended without a clear answer. "
        f"{'You can look' if agreed else 'Look first'} with: {_look(environment)}"
    )
    return (
        *((earlier,) if open_save else ()),
        f"Account: {team}. Everyone in this account will use it.",
        f"It replaces the {label} key that is in {cloud} now."
        if replaces
        else f"There is no {label} key in {cloud} yet.",
        "Cloud tasks use the provider that was saved last, so they will use this one.",
        _NOT_FETCHED,
    )


def ended_words(result: ModelCloudSyncResult) -> str:
    """How one save ended. "Nothing was sent" stands only where that is known."""
    label, cloud = provider_label(result.provider), cloud_name(result.environment)
    if result.status is EnumCloudSyncStatus.DONE:
        return f"Your {label} key now works in {cloud} too."
    if result.status is EnumCloudSyncStatus.NOT_KNOWN or result.why is None:
        silent = result.why is EnumCloudSyncWhy.NO_ANSWER
        what = "did not answer" if silent else "had a problem"
        return (
            f"{start(cloud)} {what}. "
            f"Your {label} key may or may not be saved there. "
            f"Look with: {_look(result.environment)}. It still works on this computer."
        )
    why = why_words(result.why, result.environment)
    if result.why is EnumCloudSyncWhy.REFUSED and result.detail:
        reason = result.detail.rstrip(".")
        why = f"{start(cloud)} did not take your {label} key: {reason}."
    if result.why in _TO_THE_KEY:
        return f"{why} The key still works on this computer."
    return f"{why} {NOTHING_SENT}"


def stopped_words(provider: str, environment: str) -> str:
    """After Ctrl-C or an unexpected error while a save was on its way."""
    label, cloud = provider_label(provider), cloud_name(environment)
    return (
        f"onex stopped before {cloud} gave a clear answer. Your {label} key may be saved "
        f"there. Look with: {_look(environment)}"
    )


class HandlerCloudProviderWords:
    """Says where each provider of a list is: here, in the cloud, or both."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, listed: ModelCloudProviderListResult) -> ModelCloudProviderPlaces:
        """When the list was not read, the note says why, and no provider is called "only on
        this computer"."""
        environment, cloud = listed.environment, cloud_name(listed.environment)
        account_told = listed.account_why is not EnumCloudSyncWhy.ACCOUNT_NOT_TOLD
        note = ""
        if listed.why is not None:
            note = why_words(listed.why, environment)
        elif not listed.providers:
            note = f"No provider is set up here or in {cloud}."
        elif listed.models_there is False:
            note = f"{start(cloud)} does not show models and their order yet."
        return ModelCloudProviderPlaces(
            title=""
            if listed.why
            else f"{start(cloud)}, account {listed.team or 'not known'}",
            places=tuple(
                ModelCloudProviderPlace(
                    provider=row.provider,
                    label=provider_label(row.provider),
                    place=_place(row, environment),
                    here=row.here,
                    in_cloud=row.in_cloud,
                    differs=_differs(row, environment, account_told=account_told),
                )
                for row in listed.providers
            ),
            note=note,
            account_told=account_told,
            command=_look(environment),
        )


#: Which keys a person already answered about, so that onex asks once, and which saves were begun
#: without a known end. Each entry is for one key, provider, account and environment. The file
#: holds no key, only a salted hash.
_FILE = "cloud-key-answers.json"


def _read(file: str) -> dict[str, object]:
    """One of onex's small files. One that cannot be read holds nothing: onex asks again."""
    try:
        kept = json.loads((user_config_path().parent / file).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def _keep(container: ModelONEXContainer, file: str, name: str, value: object) -> None:
    """Write one entry, or remove it with None: the file is replaced whole, for its owner
    only, and by one onex at a time, so that no entry of another window is lost. When that
    fails, onex asks again; what was sent stays sent, so it is no error of the command."""
    turn = user_config_path().parent / f"{file}.lock"
    wait = container.get_service(CloudProviderSessions).keep_wait_seconds
    with contextlib.suppress(OSError), private_append(turn) as handle:
        wait_for_flock(handle, turn, wait)
        kept = {**_read(file), name: value}
        _write(file, {name: value for name, value in kept.items() if value is not None})


def _write(file: str, kept: dict[str, object]) -> None:
    path = user_config_path().parent / file
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".cloud-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(kept, stream)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _mark(salt: str, key: SecretStr) -> str:
    value = key.get_secret_value().strip().encode()
    return f"{salt}:{hashlib.sha256(salt.encode() + value).hexdigest()}"


class HandlerCloudKeyAnswers:
    """Reads one entry, keeps it or drops it."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelCloudKeyAnswer) -> ModelCloudKeyAnswered:
        name = json.dumps(
            [
                request.about,
                request.environment,
                str(request.team_id),
                request.provider,
            ]
        )
        mark = str(_read(_FILE).get(name, ""))
        same = _mark(mark.partition(":")[0], request.key) == mark
        if request.keep:
            _keep(
                self._container, _FILE, name, _mark(secrets.token_hex(16), request.key)
            )
        elif request.drop and same:
            _keep(self._container, _FILE, name, None)
        else:
            return ModelCloudKeyAnswered(answered=same)
        return ModelCloudKeyAnswered(answered=request.keep)


def _signed_in(environment: str) -> bool:
    """Whether a person is signed in to the environment in use, read from this computer."""
    from omnimarket.nodes.node_onex_sign_in_effect.cli import signed_in_account

    return environment == run_environment()[0] and signed_in_account() is not None


def cloud_container_here() -> ModelONEXContainer:
    """The node's handlers, with the sign-in of the onex that runs here."""
    return create_cloud_provider_container(_signed_in)


class HandlerCloudKeyOffer:
    """Reads the account's keys first, so that the question can name the one it replaces."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelCloudKeyOfferRequest) -> ModelCloudKeyOffer:
        """Nothing is sent but the requests for the list and for the account's name. Without
        both there is no question: nobody knows then who gets the key and what it replaces.
        A person who will be asked waits for them, so they get the short limit."""
        environment = run_environment()[0]
        listed = self._container.get_service(HandlerCloudProviderList).handle(
            ModelCloudProviderListRequest(
                environment=environment,
                here=(request.provider,),
                soon=not request.agreed,
            )
        )
        offer = ModelCloudKeyOffer(
            asked=request, listed=listed, why=listed.why or listed.account_why
        )
        if offer.why is not None:
            return offer
        open_save = self._note(offer, "open_save")
        return offer.model_copy(
            update={
                "answered": self._note(offer, "question"),
                "open_save": open_save,
                "question": question(environment),
                "facts": question_facts(
                    request.provider,
                    environment,
                    listed.team or "",
                    replaces=bool(self._now(offer).in_cloud),
                    open_save=open_save,
                    agreed=request.agreed,
                ),
            }
        )

    def decline(self, offer: ModelCloudKeyOffer) -> None:
        """A no: nothing is sent, and this key is not asked about again by itself."""
        self._note(offer, "question", keep=True)

    def accept(self, offer: ModelCloudKeyOffer) -> ModelCloudSyncResult:
        """A yes to the facts of ``offer``: the key is sent once. When the environment, the
        account or the key it replaces changed since, nothing is sent. The save is noted before
        it begins, so also one that is cut off is known the next time."""
        asked, listed = offer.asked, offer.listed
        yes = ModelCloudKeyYes(
            provider=asked.provider,
            environment=listed.environment,
            team_id=self._account(offer),
            replaces=self._now(offer).api_key_ref,
            key=asked.key,
        )
        self._note(offer, "open_save", keep=True)
        ended = self._container.get_service(HandlerCloudProviderKeySave).handle(
            ModelCloudProviderKeySaveRequest(
                environment=listed.environment,
                provider=asked.provider,
                models=asked.models,
                key=asked.key,
                yes=yes,
            )
        )
        done = ended.status is EnumCloudSyncStatus.DONE
        if done:
            self._note(offer, "question", keep=True)
            if asked.models:  # both sides have these models now
                name = [listed.environment, str(listed.team_id), asked.provider]
                _keep(self._container, _ORDERS, json.dumps(name), list(asked.models))
        # A save that surely did nothing says nothing about an earlier one.
        if done or (
            ended.status is EnumCloudSyncStatus.NOT_DONE and not offer.open_save
        ):
            self._note(offer, "open_save", drop=True)
        return ended

    @staticmethod
    def _account(offer: ModelCloudKeyOffer) -> UUID:
        """The account that the facts name. Without one nobody was asked, so no yes counts."""
        if offer.listed.team_id is None:
            raise CloudNotUsableError(EnumCloudSyncWhy.ACCOUNT_NOT_TOLD)
        return offer.listed.team_id

    @staticmethod
    def _now(offer: ModelCloudKeyOffer) -> ModelCloudProvider:
        """The provider's row in the list, which was asked for with it."""
        provider = offer.asked.provider
        return next(row for row in offer.listed.providers if row.provider == provider)

    def _note(
        self,
        offer: ModelCloudKeyOffer,
        about: Literal["question", "open_save"],
        *,
        keep: bool = False,
        drop: bool = False,
    ) -> bool:
        """What is known about this key, or a change of it."""
        answers = self._container.get_service(HandlerCloudKeyAnswers)
        return answers.handle(
            ModelCloudKeyAnswer(
                environment=offer.listed.environment,
                team_id=self._account(offer),
                provider=offer.asked.provider,
                key=offer.asked.key,
                about=about,
                keep=keep,
                drop=drop,
            )
        ).answered


class HandlerModelsCloudCommand:
    """Prints one list of providers, for a person or as JSON."""

    def __init__(self, container: ModelONEXContainer, *, as_json: bool = False) -> None:
        self._container = container
        self._as_json = as_json

    def handle(
        self, request: ModelCloudProviderListRequest
    ) -> ModelCloudProviderListResult:
        listed = self._container.get_service(HandlerCloudProviderList).handle(request)
        if self._as_json:
            click.echo(listed.model_dump_json())
            return listed
        said = self._container.get_service(HandlerCloudProviderWords).handle(listed)
        if said.title:
            click.echo(said.title)
        for row in said.places:
            click.echo(f"{row.label:<{LABEL_WIDTH}} {row.place}")
            if row.differs:
                click.echo(f"  {row.differs}")
        if said.note:
            click.echo(said.note, err=listed.why is not None)
        return listed


@click.group("cloud", invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True, help="Print one JSON document.")
@click.pass_context
def cloud_command(ctx: click.Context, as_json: bool) -> None:
    """Which providers are on this computer, in your cloud, or both.

    Your cloud is the one of the environment in use: onex --dev reads only dev, onex
    --staging only staging. Everyone in your account shares its provider keys. A key is
    never shown.
    """
    if ctx.invoked_subcommand is not None:
        return
    command = HandlerModelsCloudCommand(cloud_container_here(), as_json=as_json)
    listed = command.handle(
        ModelCloudProviderListRequest(
            environment=run_environment()[0],
            here=tuple(row.provider for row in listed_here(True) if row.set_up),
        )
    )
    if listed.why is not None:
        raise click.exceptions.Exit(1)


def cloud_key_offers() -> HandlerCloudKeyOffer:
    """The question's handler for the onex that runs here."""
    return cloud_container_here().get_service(HandlerCloudKeyOffer)


def _terminal() -> bool:
    """Whether a person can answer here; piped text is no person."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _stop(*words: str) -> NoReturn:
    """Say why the key stays here, and end with an error code."""
    click.echo(" ".join(word for word in words if word), err=True)
    raise click.exceptions.Exit(1)


def _takes_no_key(provider: str) -> bool:
    """A provider that is an address: the cloud takes none."""
    settings = ModelCloudProviderSyncSettings.model_validate({})
    return provider in settings.address_providers


def _tested(provider: str) -> bool:
    """Whether the key saved now passed its last test. The record names no key, so a test from
    before this key was saved was of an earlier one."""
    ref = credential_store.resolve_local_byok_credential_ref(provider) or ""
    saved = credential_store.local_credential_registered_at(ref) or ""
    try:
        kept = json.loads(
            credential_store.local_model_tests_path().read_text(encoding="utf-8")
        )
        test = kept[provider]
        moment = in_utc(datetime.fromisoformat(test["tested_at"]))
        this_key = moment >= in_utc(datetime.fromisoformat(saved))
        return this_key and test["status"] == "passed"
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _offer(
    provider: str, key: SecretStr, *, agreed: bool
) -> tuple[HandlerCloudKeyOffer, ModelCloudKeyOffer]:
    offers = cloud_key_offers()
    models = credential_store.resolve_local_byok_credential_models(provider)
    return offers, offers.handle(
        ModelCloudKeyOfferRequest(
            provider=provider, models=tuple(models), key=key, agreed=agreed
        )
    )


def _not_asked(offer: ModelCloudKeyOffer) -> str:
    """Why there is no question about this key."""
    environment, listed = offer.listed.environment, offer.listed
    cloud = cloud_name(environment)
    more = ""
    if listed.why in CLOUD_ANSWERS:
        more = (
            f"onex could not read the keys in {cloud}, so it does not know if this key "
            "would replace one."
        )
    elif listed.account_why not in (None, EnumCloudSyncWhy.ACCOUNT_NOT_TOLD):
        more = "onex must know first whose account your cloud key is for."
    why = why_words(offer.why, environment) if offer.why else ""
    return " ".join(word for word in (why, more, NOTHING_SENT) if word)


def _ask_and_send(
    offers: HandlerCloudKeyOffer,
    offer: ModelCloudKeyOffer,
    *,
    yes: bool,
    err: bool = False,
) -> None:
    """Say what a yes means, ask unless it was given, and send the key once."""
    environment = offer.listed.environment
    if offer.why is not None:
        _stop(_not_asked(offer))
    click.echo(f"Your {provider_label(offer.asked.provider)} key:", err=err)
    for line in offer.facts:
        click.echo(f"  {line}", err=err)
    if not yes:
        try:
            agreed = click.confirm(offer.question, default=False)
        except click.Abort:  # Ctrl-C or a closed input is no answer to keep
            click.echo(f"\n{NOTHING_SENT}", err=True)
            raise
        if not agreed:
            try:
                offers.decline(offer)
            except _ANY_ERROR:  # the no counts; onex may only ask again
                _log_problem()
            click.get_current_context().meta[_SAID_NO] = True
            click.echo(NOTHING_SENT)
            return
    try:
        ended = offers.accept(offer)
    except KeyboardInterrupt:
        _stop(stopped_words(offer.asked.provider, environment))
    except _ANY_ERROR:
        _log_problem()
        _stop(stopped_words(offer.asked.provider, environment))
    if ended.status is not EnumCloudSyncStatus.DONE:
        _stop(ended_words(ended))
    click.echo(ended_words(ended), err=err)


@cloud_command.command("add")
@click.argument("provider", type=ModelProviderChoice())
@click.option(
    "--yes",
    is_flag=True,
    help="Send this one key without the question, as a script must.",
)
def add_command(provider: str, yes: bool) -> None:
    """Use PROVIDER's key, saved on this computer, in your cloud too.

    onex says which account gets the key and whether it replaces one, and asks before it
    sends. Without a terminal, only --yes is a yes.
    """
    label = provider_label(provider)
    if _takes_no_key(provider):
        address = EnumCloudSyncWhy.NEEDS_ADDRESS
        _stop(why_words(address, run_environment()[0]), NOTHING_SENT)
    key = stored_key(provider)
    if key is None:
        _stop(
            f"There is no {label} key on this computer.",
            # Its question is about the environment in use, so it is named too.
            f"Run: {_onex(run_environment()[0])} models add {provider}.",
            NOTHING_SENT,
        )
    if credential_store.local_byok_key_test_failed(provider):
        _stop(
            f"The last test of your {label} key failed.",
            f"Run: onex models test {provider}.",
            NOTHING_SENT,
        )
    if not _tested(provider):
        _stop(
            f"Your {label} key has not passed a test yet.",
            f"Run: onex models test {provider}.",
            NOTHING_SENT,
        )
    if not yes and not _terminal():
        _stop("Without a terminal, onex sends a key only with --yes.", NOTHING_SENT)
    _ask_and_send(*_offer(provider, key, agreed=yes), yes=yes)


def say_not_sent(provider: str) -> None:
    """After ``onex models add --cloud`` of a key whose test the provider put off."""
    environment = run_environment()[0]
    click.echo(
        f"Your {provider_label(provider)} key was not sent to {cloud_name(environment)}, "
        f"because it has not passed a test yet. Run: onex models test {provider}, "
        f"then: {_onex(environment)} models cloud add {provider}",
        err=True,
    )


def offer_after_test(provider: str, *, yes: bool, as_json: bool) -> None:
    """``onex models add``'s one question, after ``provider``'s key passed its test.

    Only a person at a terminal is asked, and once for each key. Someone who does not use
    the cloud hears nothing. ``yes`` is ``--cloud``: it is not asked, and a key that did
    not get there ends with an error code."""
    if _takes_no_key(provider) or (not yes and (as_json or not _terminal())):
        return
    try:
        key = stored_key(provider)
        if key is None:
            return
        offers, offer = _offer(provider, key, agreed=yes)
    except _ANY_ERROR:  # the add itself worked
        _log_problem()
        if yes:
            _stop(_NOT_COMPARED, NOTHING_SENT)
        click.get_current_context().meta[_SAID_NO] = True
        click.echo(f"{_NOT_COMPARED} {NOTHING_SENT}", err=True)
        return
    no_cloud = offer.listed.why is not None and offer.listed.why not in CLOUD_ANSWERS
    if not yes and (no_cloud or offer.answered):
        return
    if not yes and offer.why is not None:  # the add itself worked
        click.echo(_not_asked(offer), err=True)
        return
    _ask_and_send(offers, offer, yes=yes, err=as_json)


#: No cloud here, by the person's own choice or this version's: nothing to say about it.
_NO_CLOUD: Final = (EnumCloudSyncWhy.KEPT_HERE, EnumCloudSyncWhy.TURNED_OFF)


def cloud_places_now(here: tuple[str, ...]) -> ModelCloudProviderPlaces:
    """For /config, which also says what to do when nobody is signed in."""
    return _places_now(here, unless=_NO_CLOUD)


def saved_cloud_key(provider: str) -> tuple[SecretStr, tuple[str, ...]] | None:
    """The key of ``provider`` that is saved here, with its models in order; None for one
    that did not pass its test."""
    key = None if _takes_no_key(provider) else stored_key(provider)
    if key is None or not _tested(provider):
        return None
    return key, tuple(credential_store.resolve_local_byok_credential_models(provider))


def _places_now(
    here: tuple[str, ...], *, unless: Container[EnumCloudSyncWhy] | None = None
) -> ModelCloudProviderPlaces:
    """Where each provider is, for a list that must show without delay. Nothing for a
    reason in ``unless``; by default for every one that is no answer of the cloud."""
    container = _quick_container()
    listed = container.get_service(HandlerCloudProviderList).handle(
        ModelCloudProviderListRequest(
            environment=run_environment()[0],
            here=here,
        )
    )
    quiet = listed.why not in CLOUD_ANSWERS if unless is None else listed.why in unless
    if listed.why is not None and quiet:
        return ModelCloudProviderPlaces()
    return container.get_service(HandlerCloudProviderWords).handle(listed)


@click.command("list")
@ladder_option
@model_json
@model_verbose
def list_command(as_json: bool, verbose: bool) -> None:
    """Each provider: set up or not, its last test result, and whether your cloud has it."""
    rows = listed_here(as_json)  # OMN-21267: the rule in force first
    if as_json:
        for row in rows:
            click.echo(row.model_dump_json())
        return
    rows = offered_rows(rows, offered_providers())  # OMN-27629 AC16, OMN-23413
    try:
        said = _places_now(tuple(row.provider for row in rows if row.set_up))
    except _ANY_ERROR:  # the list of this computer shows all the same
        _log_problem()
        said = ModelCloudProviderPlaces(
            note="onex could not compare this list with your cloud."
        )
    places = {row.provider: row for row in said.places} if said.title else {}
    for row in rows:
        label = f"{MODEL_LABELS[row.provider]:<{LABEL_WIDTH}}"
        if row.provider in RETIRED_PROVIDERS:
            click.echo(f"{label} no longer offered{models_text(row)}")
        elif not row.set_up:
            click.echo(f"{label} not set up")
        else:
            say_last_test(row, label, models_text(row), verbose)
        if row.provider in places:
            place = places.pop(row.provider)
            click.echo(f"  {start(place.place)}")
            if place.differs:
                click.echo(f"  {place.differs}")
    for place in places.values():  # a provider that onex offers only with models add
        click.echo(f"{place.label:<{LABEL_WIDTH}} {place.place}")
    if said.note:
        click.echo(said.note)


#: The model order both sides had last, for each environment, account and provider. It says
#: which side changed since. The file holds model names only.
_ORDERS = "cloud-model-orders.json"


class HandlerCloudModelOrder:
    """Compares one provider's models here and in the cloud, and sends the ones here."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelCloudModelOrderRequest) -> ModelCloudModelOrder:
        """Nothing is written on either side. Without a known earlier order, two different
        ones count as changed on both sides: onex does not guess who is right. A cloud that
        lists no models is no known order."""
        environment = run_environment()[0]
        listed = self._container.get_service(HandlerCloudProviderList).handle(
            ModelCloudProviderListRequest(
                environment=environment, here=(request.provider,)
            )
        )
        row = next(r for r in listed.providers if r.provider == request.provider)
        order = ModelCloudModelOrder(
            provider=request.provider,
            environment=environment,
            team_id=listed.team_id,
            here=request.here,
            cloud=row.models,
            in_cloud=row.in_cloud,
            api_key_ref=row.api_key_ref,
            version=row.version,
            why=listed.why or listed.account_why,
        )
        if order.why is not None:
            return order
        if not row.in_cloud or not request.here:
            state = EnumCloudOrderState.NOT_IN_BOTH
        elif row.version is None:
            state = EnumCloudOrderState.NOT_SHOWN
        elif row.models == request.here:
            state = EnumCloudOrderState.SAME
            self.agreed(order, request.here)
        else:
            kept = _read(_ORDERS).get(self._name(order))
            last = tuple(kept) if isinstance(kept, list) else ()
            state = EnumCloudOrderState.CHANGED_BOTH
            if row.models and row.models in (last, request.before):
                state = EnumCloudOrderState.CHANGED_HERE
            elif last == request.here:
                state = EnumCloudOrderState.CHANGED_THERE
        return order.model_copy(update={"state": state})

    def send(self, order: ModelCloudModelOrder) -> ModelCloudSyncResult:
        """The models here, with the version of the list they were compared with."""
        ended = self._container.get_service(HandlerCloudProviderModelsChange).handle(
            ModelCloudProviderModelsChangeRequest(
                environment=order.environment,
                provider=order.provider,
                api_key_ref=order.api_key_ref or "",
                models=order.here,
                expected_version=order.version or 0,
            )
        )
        if ended.status is EnumCloudSyncStatus.DONE:
            self.agreed(order, order.here)
        return ended

    def agreed(self, order: ModelCloudModelOrder, models: tuple[str, ...]) -> None:
        """Both sides have ``models`` now."""
        _keep(self._container, _ORDERS, self._name(order), list(models))

    @staticmethod
    def _name(order: ModelCloudModelOrder) -> str:
        return json.dumps([order.environment, str(order.team_id), order.provider])


def _models_here(provider: str) -> tuple[str, ...]:
    return tuple(credential_store.resolve_local_byok_credential_models(provider))


def _not_listed_here(provider: str, names: tuple[str, ...]) -> tuple[str, ...]:
    """The ``names`` that the provider does not list for the key on this computer, by the
    check of ``onex models add-model``. A list that cannot be read stops the command."""
    label = provider_label(provider)
    key = stored_key(provider)
    plan = credential_store.resolve_local_byok_credential_plan(provider)
    backend = model_endpoints.key_backend(provider, plan)
    missing = []
    for name in names:
        read = (
            discover_byok_model_sync(backend, key, chosen=name)
            if backend is not None and key is not None
            else None
        )
        if read is None or read.outcome not in ("resolved", "not_listed"):
            _stop(
                f"onex could not read the models that {label} lists for your key on this "
                "computer. Nothing was changed."
            )
        if read.outcome == "not_listed":
            missing.append(name)
    return tuple(missing)


def _use_here(
    provider: str,
    cloud: tuple[str, ...],
    edit: Callable[[ModelModelSetupRequest], None],
) -> tuple[str, ...]:
    """The cloud's models, in its order, become the ones here in one write; the key stays.
    Gives back those that are used: one that the key here cannot use is named and left out."""
    here = _models_here(provider)
    missing = _not_listed_here(provider, tuple(m for m in cloud if m not in here))
    if missing:
        label = provider_label(provider)
        click.echo(
            f"Not taken over: {', '.join(missing)}. {label} does not list "
            f"{'them' if len(missing) > 1 else 'it'} for your key on this computer.",
            err=True,
        )
    models = tuple(m for m in cloud if m not in missing)
    if not models:
        _stop("Nothing was changed.")
    edit(
        ModelModelSetupRequest(
            operation="replace_models", provider=provider, models=models
        )
    )
    return models


_CHANGED: Final[dict[EnumCloudOrderState, str]] = {
    EnumCloudOrderState.CHANGED_HERE: "They were changed on this computer.",
    EnumCloudOrderState.CHANGED_THERE: "They were changed in {cloud}.",
    EnumCloudOrderState.CHANGED_BOTH: "They are different on the two sides.",
}


def _both_lists(order: ModelCloudModelOrder) -> tuple[str, ...]:
    """Both lists, as they are tried."""
    cloud = cloud_name(order.environment)
    return (
        f"Your {provider_label(order.provider)} models, first tried first:",
        f"  on this computer: {', '.join(order.here)}",
        f"  in {cloud}: {', '.join(order.cloud) or 'none'}",
        *((_CHANGED[order.state].format(cloud=cloud),) if order.state else ()),
    )


def _order_words(ended: ModelCloudSyncResult) -> str:
    """How sending the models here ended."""
    cloud = start(cloud_name(ended.environment))
    if ended.status is EnumCloudSyncStatus.DONE:
        return f"{cloud} now uses the same models and order."
    if ended.status is EnumCloudSyncStatus.NOT_KNOWN or ended.why is None:
        silent = ended.why is EnumCloudSyncWhy.NO_ANSWER
        what = "did not answer" if silent else "had a problem"
        return (
            f"{cloud} {what}. It may or may not use the new order. "
            f"Look with: {_look(ended.environment)}"
        )
    said = ended.detail if ended.why is EnumCloudSyncWhy.REFUSED else ""
    return f"{why_words(ended.why, ended.environment)} {said}".rstrip()


@cloud_command.command("order")
@click.argument("provider", type=ModelProviderChoice())
@click.option(
    "--use",
    type=click.Choice(["here", "cloud"]),
    help="Which side's models to use on both, without the question.",
)
def order_command(
    provider: str, use: str | None, *, edit: Callable[[ModelModelSetupRequest], None]
) -> None:
    """Use the same models, in the same order, here and in your cloud.

    onex shows both lists and asks which one to use. Everyone in your account uses the
    cloud's list. Nothing changes without an answer.
    """
    label, orders = provider_label(provider), cloud_model_orders()
    while True:
        order = orders.handle(
            ModelCloudModelOrderRequest(provider=provider, here=_models_here(provider))
        )
        cloud = cloud_name(order.environment)
        if order.why is not None:
            _stop(why_words(order.why, order.environment), "Nothing was changed.")
        if order.state is EnumCloudOrderState.NOT_IN_BOTH:
            _stop(
                f"{label} is not set up both on this computer and in {cloud}.",
                f"Nothing was changed. Look with: {_look(order.environment)}",
            )
        if order.state is EnumCloudOrderState.NOT_SHOWN:
            _stop(
                f"{start(cloud)} does not show models and their order yet.",
                "Nothing was changed.",
            )
        if order.state is EnumCloudOrderState.SAME:
            click.echo(f"The same here and in {cloud}: {', '.join(order.here)}")
            return
        for line in _both_lists(order):
            click.echo(line, err=True)
        answer = use
        if answer is None:
            if not _terminal():
                _stop(
                    "Without a terminal, name a side with --use. Nothing was changed."
                )
            answer = click.prompt(
                "Which one do you want to use on both sides?",
                type=click.Choice(["here", "cloud", "neither"]),
                default="neither",
            )
        if answer == "cloud" and order.cloud:
            whole = _use_here(provider, order.cloud, edit) == order.cloud
            if whole:
                orders.agreed(order, order.cloud)
            which = "models" if whole else "other models"
            click.echo(f"This computer now uses the {which} of {cloud}.", err=True)
            return
        if answer != "here":
            click.echo("Nothing was changed.", err=True)
            return
        ended = orders.send(order)
        if ended.status is EnumCloudSyncStatus.DONE:
            click.echo(_order_words(ended), err=True)
            return
        if ended.why is not EnumCloudSyncWhy.CHANGED_ELSEWHERE:
            _stop(_order_words(ended))
        # Someone changed them meanwhile: the answer was about another list.
        click.echo(f"{_order_words(ended)} Nothing was changed.", err=True)
        if use is not None:
            _stop("Run the command again.")


def _quick_container() -> ModelONEXContainer:
    """For what a person waits for on the screen: the cloud gets a few seconds."""
    settings = ModelCloudProviderSyncSettings.model_validate({})
    soon = {"timeout_seconds": settings.show_timeout_seconds}
    return create_cloud_provider_container(_signed_in, settings.model_copy(update=soon))


def cloud_model_orders() -> HandlerCloudModelOrder:
    """The order's handler for the onex that runs here."""
    return _quick_container().get_service(HandlerCloudModelOrder)


#: A later try can read the cloud's list.
_PASSES: Final = (EnumCloudSyncWhy.NO_ANSWER, EnumCloudSyncWhy.CLOUD_PROBLEM)
#: `onex models cloud order` could not change the models there either.
_NO_ORDER_THERE: Final = (EnumCloudSyncWhy.GONE, EnumCloudSyncWhy.NOT_THERE_YET)


def _after_change(provider: str, before: tuple[str, ...]) -> ModelCloudPart:
    """Models were changed here: send them to the environment in use when the provider is
    there too and nobody changed them there. Otherwise say what to do."""
    here = _models_here(provider)
    if here == before or _takes_no_key(provider):
        return ModelCloudPart()
    orders = cloud_model_orders()
    order = orders.handle(
        ModelCloudModelOrderRequest(provider=provider, here=here, before=before)
    )

    def part(*lines: str, status: EnumCloudSyncStatus | None = None) -> ModelCloudPart:
        return ModelCloudPart(lines=lines, environment=order.environment, status=status)

    label, cloud = provider_label(provider), cloud_name(order.environment)
    one_list = _one_list(provider, order.environment)
    why = why_words(order.why, order.environment) if order.why else ""
    if not here:  # the key was removed, so there is no order to send
        if order.api_key_ref:
            return part(
                f"Your {label} key is still in {cloud}, and cloud tasks can use it. To take "
                "it out there, disconnect it on the Provider API Keys page of the web app.",
            )
        if order.why in CLOUD_ANSWERS and order.in_cloud is None:
            unknown = f"onex does not know if your {label} key is still there."
            return part(f"{why} {unknown}")
    elif order.why in CLOUD_ANSWERS:
        if order.in_cloud is False:
            return part()
        said = f"{why} Your new {label} models were not sent."
        if order.why is EnumCloudSyncWhy.CLOUD_KEY_REFUSED:  # a new one comes first
            said = f"{said} Then run: {one_list}"
        elif order.why in _PASSES:
            said = f"{said} Run: {one_list}"
        return part(said)
    elif order.state is EnumCloudOrderState.CHANGED_HERE:
        try:
            ended = orders.send(order)
            said = _order_words(ended)
        except _ANY_ERROR:  # it may have arrived, and an undo must know that
            _log_problem()
            return part(_NOT_COMPARED, status=EnumCloudSyncStatus.NOT_KNOWN)
        if ended.status is not EnumCloudSyncStatus.DONE and (
            ended.why not in _NO_ORDER_THERE
        ):
            said = f"{said.rstrip('.')}. Run: {one_list}"
        return part(said, status=ended.status)
    elif order.state is EnumCloudOrderState.SAME:
        return part(status=EnumCloudSyncStatus.DONE)
    elif order.state in _CHANGED:
        return part(*_both_lists(order), f"Nothing was sent. Run: {one_list}")
    return part()


def _one_list(provider: str, environment: str) -> str:
    """The command that shows both lists and makes them one."""
    return f"{_look(environment)} order {provider}"


def _after_undo(
    provider: str, removal: ModelCloudPart, undo: ModelCloudPart
) -> ModelCloudPart:
    """The cloud part of an undo. When the removal went to the cloud, or may have, and the
    undo neither sent the longer list there nor says why not, the person must hear it."""
    done = EnumCloudSyncStatus.DONE
    if removal.status not in (done, EnumCloudSyncStatus.NOT_KNOWN):
        return undo
    if undo.environment == removal.environment and (
        # A removal without a clear answer can still arrive after the lists were the same.
        undo.lines or removal.status is undo.status is done
    ):
        return undo
    shorter = (
        f"{start(cloud_name(removal.environment))} may still have the shorter list of your "
        f"{provider_label(provider)} models. Run: {_one_list(provider, removal.environment)}"
    )
    return undo.model_copy(update={"lines": (*undo.lines, shorter)})


def cloud_follows(
    provider: str, undoes: ModelCloudPart | None = None
) -> Callable[[], ModelCloudPart]:
    """Call this before the models of ``provider`` change here, and what it gives back after
    the change: that sends them, as ``_after_change`` says, and gives the lines for the
    person. Without a key before, or with another one now, it does nothing: only the question
    about a key may change the cloud then. ``undoes`` is the cloud part of the removal that
    the change takes back.

    The change is made whatever happens here, so an error of any kind is one plain line."""
    key: SecretStr | None = None
    before: tuple[str, ...] = ()
    unread = False
    try:
        key = stored_key(provider)
        if key is not None:
            before = _models_here(provider)
    except _ANY_ERROR:
        _log_problem()
        unread = True

    def compared() -> ModelCloudPart:
        if unread:
            return ModelCloudPart(lines=(_NOT_COMPARED,))
        try:
            if key is None or stored_key(provider) not in (key, None):
                return ModelCloudPart()
            return _after_change(provider, before)
        except _ANY_ERROR:
            _log_problem()
            return ModelCloudPart(lines=(_NOT_COMPARED,))

    def after() -> ModelCloudPart:
        part = compared()
        return part if undoes is None else _after_undo(provider, undoes, part)

    return after


def with_cloud_order(
    models_group: click.Group,
    edit: Callable[[ModelModelSetupRequest], None],
) -> None:
    """After each of these commands of ``onex models``, a provider's changed models also go
    to the environment in use. The command's own work stays done whatever the cloud says.
    ``edit`` changes a key's models here; ``order`` gets it too."""
    if order_command.callback is not None:
        order_command.callback = functools.partial(order_command.callback, edit=edit)
    for _, name in AS_DATA_FOR:
        command = models_group.commands[name]
        run = command.callback
        if run is None:
            continue
        command.callback = _then_send(run)
        command.params.append(
            click.Option((AS_DATA, "as_data"), is_flag=True, hidden=True)
        )


def _then_send(run: Callable[..., None]) -> Callable[..., None]:
    @functools.wraps(run)
    def changed(*args: object, as_data: bool = False, **named: object) -> None:
        # ``models first --clear`` names no provider, so no key is found for it.
        after = cloud_follows(str(named["provider"] or "").lower())
        try:
            run(*args, **named)
        except KeyKeptExit:  # it ends with an error code, and the models are changed
            _tell(after(), as_data=as_data)
            raise
        if click.get_current_context().meta.get(_SAID_NO):
            return
        try:
            part = after()
        except KeyboardInterrupt:  # the command ends, and its own change is made
            _tell(ModelCloudPart(lines=(_NOT_COMPARED,)), as_data=as_data)
            raise
        _tell(part, as_data=as_data)

    return changed


def _tell(part: ModelCloudPart, *, as_data: bool) -> None:
    """As data also when there is nothing to read: the TUI then knows that, too."""
    lines = (part.model_dump_json(),) if as_data else part.lines
    for line in lines:
        click.echo(line, err=True)
