# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Connects this computer to one cloud environment and answers its tasks with the person's own model (OMN-28703).

The computer starts every connection. It announces the chosen model only after the cloud took one
full exchange without it, and only while the person's own server lists that model. The parts are the
gateway forwarder's own (omnibase_infra node_bus_forwarder_effect) over an in-process bus.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import jwt
import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_core.models.delegation.wire import (
    ModelInferenceIntent,
    ModelInferenceResponseData,
)
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.protocols.event_bus import (
    ProtocolEventBusPublisher,
    ProtocolEventBusSubscriber,
)
from omnibase_infra.errors import InfraUnavailableError
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.models import ModelEventMessage
from omnibase_infra.gateway.models.model_gateway_attachment import (
    ModelGatewayAttachment,
)
from omnibase_infra.idempotency.store_sqlite import StoreIdempotencySqlite
from omnibase_infra.nodes import node_bus_forwarder_effect
from omnibase_infra.nodes.node_bus_forwarder_effect.models import (
    ModelGatewayForwarderConfig,
    ModelGatewayHttpsInboundConfig,
    ModelGatewayTenantIdentity,
)
from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_attach_keeper import (
    NodeGatewayAttachKeeper,
)
from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_container_bus import (
    NodeGatewayContainerBus,
    resolve_gateway_container_bus,
)
from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_delivery import (
    NodeGatewayDelivery,
)
from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_forwarder import (
    ServiceGatewayForwarder,
)
from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_https_inbound_source import (
    NodeGatewayHttpsInboundSource,
)
from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_https_ingest import (
    NodeGatewayHttpsIngest,
)
from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_pull_cursor_adapter import (
    NodeGatewayPullCursor,
)
from omnibase_infra.utils.util_topic_event_type import derive_event_type_from_topic
from pydantic import SecretStr, ValidationError

from omnimarket.models.model_own_computer import (
    EnumOwnComputerReason,
    EnumOwnComputerState,
    ModelOwnComputerConnectRequest,
    ModelOwnComputerConnectResult,
    ModelOwnComputerRecord,
    ModelOwnComputerSettings,
    ModelOwnComputerYes,
    ModelOwnServer,
    ModelOwnTask,
)
from omnimarket.models.model_tenant_machine_model import OWN_MACHINE_ROUTE
from omnimarket.nodes import node_llm_delegation_call_effect
from omnimarket.nodes.contract_topics import (
    contract_topic,
    contract_topic_of_payload,
)
from omnimarket.nodes.node_own_computer_connect_effect.protocols.protocol_own_computer import (
    ProtocolOwnComputerRecord,
    ProtocolOwnModelServers,
    ProtocolSignIns,
)

logger = logging.getLogger(__name__)

_FORWARDER = "node_bus_forwarder_effect"
_FORWARDER_CONTRACT = Path(str(node_bus_forwarder_effect.__file__)).with_name(
    "contract.yaml"
)
_INFERENCE_CONTRACT = Path(str(node_llm_delegation_call_effect.__file__)).with_name(
    "contract.yaml"
)
_ANSWERS = contract_topic(
    _INFERENCE_CONTRACT, "publish_topics", "inference-response.v1"
)

_ACCOUNT_REFUSED = {
    "owns no account": EnumOwnComputerReason.NO_ACCOUNT,
    "tenant is not active": EnumOwnComputerReason.ACCOUNT_NOT_ACTIVE,
}
_SIGN_IN_GONE = frozenset(
    {
        EnumCoreErrorCode.AUTHENTICATION_ERROR,
        EnumCoreErrorCode.CONFIGURATION_NOT_FOUND,
    }
)
_SIGN_IN_UNREADABLE = frozenset(
    {
        EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR,
        EnumCoreErrorCode.INVALID_CONFIGURATION,
        EnumCoreErrorCode.PERMISSION_DENIED,
    }
)
#: What a look can find while the server works on a task that will still be answered.
_MAYBE_BUSY = (
    EnumOwnComputerReason.SERVER_SILENT,
    EnumOwnComputerReason.SERVER_AWAY,
    EnumOwnComputerReason.SETTINGS_UNREADABLE,
)
_HIDDEN = "[your model server]"
#: So often the cloud refuses one answer before onex gives it up.
_REFUSALS = 2
# What the container is asked for.
_STATE: type[Any] = ProtocolOwnComputerRecord
_SERVERS: type[Any] = ProtocolOwnModelServers
_SIGN_INS: type[Any] = ProtocolSignIns


class ConnectionEndedError(Exception):
    """The connection cannot go on; ``reason`` says why."""

    def __init__(self, reason: EnumOwnComputerReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


class ServerAwayError(Exception):
    """The person's own server stopped answering; the computer connects again when it is back."""


class _ChosenModelOnly(httpx.AsyncBaseTransport):
    """Answers the attach keeper's question for models: the chosen one, if the server lists it now."""

    def __init__(self, model: str, ready: Callable[[], Awaitable[bool]]) -> None:
        self._model = model
        self._ready = ready

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not await self._ready():
            return httpx.Response(503, request=request)
        return httpx.Response(
            200, json={"data": [{"id": self._model}]}, request=request
        )


@contextlib.contextmanager
def _cancel_kept(request: httpx.Request) -> Iterator[None]:
    """Raises a cancel that the call of ``request`` has swallowed: anyio can lose one while it opens
    a connection. A session ends by a cancel and waits for its parts, so it would wait for ever.
    """
    task = asyncio.current_task()
    assert task is not None
    before = task.cancelling()

    async def look(step: str, _: object) -> None:
        # Not sent any more: the cloud can hold a pull longer than a session has for its end.
        if step.endswith("send_request_headers.started") and task.cancelling() > before:
            raise asyncio.CancelledError

    request.extensions["trace"] = look
    try:
        yield
    finally:
        if task.cancelling() > before:
            raise asyncio.CancelledError


class _Client(httpx.AsyncClient):
    """The client of the pulls and of the answers. It ends with the task that it runs in."""

    async def send(self, request: httpx.Request, **how: Any) -> httpx.Response:
        with _cancel_kept(request):
            return await super().send(request, **how)


class _CloudClient(httpx.AsyncClient):
    """The attach keeper's client. It tells how each call ended: the keeper only logs a lost detach."""

    def __init__(
        self,
        ended: Callable[[httpx.Request, httpx.Response | None, datetime], None],
        mounts: dict[str, httpx.AsyncBaseTransport | None] | None = None,
    ) -> None:
        super().__init__(mounts=mounts)
        self._ended = ended

    async def send(self, request: httpx.Request, **how: Any) -> httpx.Response:
        asked_at = datetime.now(UTC)
        with _cancel_kept(request):
            try:
                response = await super().send(request, **how)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                raise  # it never left this computer
            except BaseException:
                self._ended(request, None, asked_at)
                raise
            self._ended(request, response, asked_at)
            return response


class _Keeper(NodeGatewayAttachKeeper):
    """Its close can leave the session open, for a task the cloud still waits for."""

    leave_open = False

    async def _detach(
        self, client: httpx.AsyncClient, attachment: ModelGatewayAttachment
    ) -> None:
        if not self.leave_open:
            await super()._detach(client, attachment)


class _TellingIngest(NodeGatewayHttpsIngest):
    """The forwarder's way out. It tells which records the cloud has taken, and which it refuses."""

    def __init__(
        self,
        *,
        taken: Callable[[bytes], None],
        given_up: Callable[[bytes], bool],
        **how: Any,
    ) -> None:
        super().__init__(**how)
        self._taken = taken
        self._given_up = given_up

    async def publish_batch(
        self, records: list[tuple[str, bytes | None, bytes, object | None]]
    ) -> None:
        try:
            await super().publish_batch(records)
        except InfraUnavailableError:
            raise
        except RuntimeError:
            # The cloud refuses a whole batch for one bad record, so each one goes alone.
            if len(records) > 1:
                for record in records:
                    await self.publish_batch([record])
            elif not self._given_up(records[0][2]):
                raise
            return
        for _, _, value, _ in records:
            self._taken(value)


@dataclass
class _Unconfirmed:
    """An answer on its way."""

    over: asyncio.Event
    #: When the model had answered, by the monotonic clock.
    since: float
    refusals: int = 0


@dataclass(frozen=True)
class _Session:
    """The open parts of one attached session."""

    config: ModelGatewayForwarderConfig
    keeper: NodeGatewayAttachKeeper
    source: NodeGatewayHttpsInboundSource
    ingest: NodeGatewayHttpsIngest
    local: NodeGatewayContainerBus
    bus: EventBusInmemory
    #: Set when it no longer takes answers.
    over: asyncio.Event


class OwnComputerSwitch:
    """How the onex that holds the connection ends it, and hears of each change."""

    def __init__(
        self, on_change: Callable[[ModelOwnComputerRecord], None] | None = None
    ) -> None:
        self.on_change = on_change
        self.stopped = asyncio.Event()

    def stop(self) -> None:
        """Disconnect; call it in the connection's own event loop."""
        self.stopped.set()


def cloud_ahead_by(
    cloud_time: datetime, *, asked_at: datetime, heard_at: datetime
) -> timedelta:
    """How far the cloud's clock is ahead of this computer's, by the time in one answer.

    A clock that agrees with it stays as it is. Any other is corrected so that it is not behind the
    cloud. Either way the error is no more than the time the call took.
    """
    if asked_at <= cloud_time <= heard_at:
        return timedelta(0)
    return cloud_time - asked_at


class CloudAttachToken:
    """Gives the current attach token. Once the cloud refuses the person, ``ended`` says why.

    Every failure is raised as the connection's own retryable error, so the attach keeper goes on;
    whoever runs the connection reads ``ended`` and stops it.
    """

    def __init__(
        self,
        *,
        environment: str,
        gateway: str,
        account: str,
        sign_ins: ProtocolSignIns,
        settings: ModelOwnComputerSettings,
    ) -> None:
        self._environment = environment
        self._gateway = gateway
        self._account = account
        self._sign_ins = sign_ins
        self._settings = settings
        self._one_exchange = asyncio.Lock()
        self._token: str | None = None
        self._renew_at = 0.0
        self._closing = False
        self._identity: ModelGatewayTenantIdentity | None = None
        self.ended: EnumOwnComputerReason | None = None

    async def current(self) -> str:
        async with self._one_exchange:
            if self._token is None or (
                not self._closing and time.monotonic() >= self._renew_at
            ):
                await self._renew()
            assert self._token is not None
            return self._token

    async def fresh(self) -> str:
        """A newly made token: a session never outlives the token it was attached with."""
        async with self._one_exchange:
            await self._renew()
            assert self._token is not None
            return self._token

    async def identity(self) -> ModelGatewayTenantIdentity:
        await self.current()
        assert self._identity is not None
        return self._identity

    def closing(self) -> None:
        """From now on the last token is good enough: a detach must work after the sign-in is gone."""
        self._closing = True

    def opening(self) -> None:
        self._closing = False

    async def _renew(self) -> None:
        if self.ended is not None:
            raise InfraUnavailableError("the cloud no longer accepts this sign-in")
        token, lasts = await asyncio.to_thread(self._exchange)
        identity = self._identity_in(token)
        if self._identity is not None and identity != self._identity:
            self._end(EnumOwnComputerReason.OTHER_ACCOUNT)
        self._identity = identity
        self._token = token
        margin = min(self._settings.token_margin_seconds, lasts / 3)
        self._renew_at = time.monotonic() + lasts - margin

    def _exchange(self) -> tuple[str, float]:
        refused: str | None = None
        for _ in range(2):
            signed_in = self._signed_in(refused)
            answer = self._ask(signed_in)
            if answer.status_code != 401:
                break
            # The cloud can end a sign-in before its time is up: renew it once, then believe it.
            refused = signed_in
        if answer.status_code == 401:
            self._end(EnumOwnComputerReason.SIGN_IN_ENDED)
        if answer.status_code == 403:
            # Any other 403 says nothing about the account: a proxy on the way can send one too.
            for words, why in _ACCOUNT_REFUSED.items():
                if words in answer.text:
                    self._end(why)
        if answer.status_code != 200:
            raise InfraUnavailableError(
                f"the token exchange answered {answer.status_code}"
            )
        try:
            body = answer.json()
            return str(body["access_token"]), float(body["expires_in"])
        except (ValueError, KeyError, TypeError):
            raise InfraUnavailableError(
                "the token exchange gave no readable token"
            ) from None

    def _signed_in(self, refused: str | None) -> str:
        try:
            session = self._sign_ins.session(self._environment, refused)
        except ModelOnexError as exc:
            if exc.error_code in _SIGN_IN_GONE:
                self._end(EnumOwnComputerReason.SIGN_IN_ENDED)
            if exc.error_code in _SIGN_IN_UNREADABLE:
                self._end(EnumOwnComputerReason.SIGN_IN_UNREADABLE)
            raise InfraUnavailableError("the sign-in could not be renewed") from exc
        if session is None:
            self._end(EnumOwnComputerReason.SIGN_IN_ENDED)
        if session.subject != self._account:
            self._end(EnumOwnComputerReason.OTHER_ACCOUNT)
        return session.access_token.get_secret_value()

    def _ask(self, signed_in: str) -> httpx.Response:
        try:
            with httpx.Client(
                timeout=self._settings.exchange_timeout_seconds
            ) as client:
                return client.post(
                    self._gateway.rstrip("/") + self._settings.exchange_path,
                    headers={"authorization": f"Bearer {signed_in}"},
                )
        except httpx.HTTPError as exc:
            raise InfraUnavailableError(
                f"the token exchange is out of reach: {type(exc).__name__}"
            ) from exc

    @staticmethod
    def _identity_in(token: str) -> ModelGatewayTenantIdentity:
        """Whose computer this is, as the cloud wrote it; the cloud checks the token, not onex."""
        try:
            claims = jwt.decode(token, options={"verify_signature": False})
            tenant = UUID(str(claims["tenant_id"]))
            return ModelGatewayTenantIdentity(
                tenant_id=tenant,
                tenant_slug=str(claims["tenant_slug"]),
                principal_id=f"t-{tenant.hex}",
            )
        except (jwt.PyJWTError, KeyError, ValueError, ValidationError):
            raise InfraUnavailableError(
                "the attach token names no readable account"
            ) from None

    def _end(self, why: EnumOwnComputerReason) -> NoReturn:
        self.ended = why
        raise InfraUnavailableError("the cloud no longer accepts this sign-in")


class HandlerOwnComputerConnect:
    """Holds one connection until it is asked to stop or can no longer go on."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    async def handle(
        self, request: ModelOwnComputerConnectRequest
    ) -> ModelOwnComputerConnectResult:
        settings = await self._container.get_service_async(ModelOwnComputerSettings)
        switch = await self._container.get_service_async(OwnComputerSwitch)
        if not settings.enabled:
            return _ended(EnumOwnComputerReason.SWITCHED_OFF)
        yes = request.yes
        if yes is None:
            return _ended(EnumOwnComputerReason.NOT_AGREED)
        if yes.environment not in settings.environments:
            return _ended(EnumOwnComputerReason.NOT_OFFERED_HERE)
        state: ProtocolOwnComputerRecord = await self._container.get_service_async(
            _STATE
        )
        servers: ProtocolOwnModelServers = await self._container.get_service_async(
            _SERVERS
        )
        sign_ins: ProtocolSignIns = await self._container.get_service_async(_SIGN_INS)
        with state.only_one(settings.lock_wait_seconds) as alone:
            if not alone:
                return _ended(EnumOwnComputerReason.ALREADY_CONNECTED)
            connection = _Connection(
                settings=settings,
                state=state,
                yes=yes,
                servers=servers,
                sign_ins=sign_ins,
                stop=switch.stopped,
                on_change=switch.on_change,
            )
            return await connection.hold()


class _Connection:
    """One run of the connection: check the server, prove the cloud, serve, and again."""

    def __init__(
        self,
        *,
        settings: ModelOwnComputerSettings,
        state: ProtocolOwnComputerRecord,
        yes: ModelOwnComputerYes,
        servers: ProtocolOwnModelServers,
        sign_ins: ProtocolSignIns,
        stop: asyncio.Event,
        on_change: Callable[[ModelOwnComputerRecord], None] | None,
    ) -> None:
        self._settings = settings
        self._state = state
        self._yes = yes
        self._servers = servers
        self._stop = stop
        self._on_change = on_change
        self._record = state.read().model_copy(
            update={
                "state": EnumOwnComputerState.NOT_CONNECTED,
                "reason": None,
                "run_id": uuid.uuid4().hex,
                "environment": yes.environment,
                "server": yes.server,
                "model": yes.model,
                "agreed": yes,
            }
        )
        self._gateway = sign_ins.gateway(yes.environment)
        self._token = CloudAttachToken(
            environment=yes.environment,
            gateway=self._gateway,
            account=yes.account,
            sign_ins=sign_ins,
            settings=settings,
        )
        self._asking: set[asyncio.Task[None]] = set()
        #: The session that takes answers now. A task can outlive the one that brought it.
        self._present: _Session | None = None
        self._can_send = asyncio.Event()
        #: The answers the cloud has not confirmed yet, by envelope.
        self._unconfirmed: dict[str, _Unconfirmed] = {}
        #: How many calls to the person's server run now.
        self._calls = 0
        #: Where to detach a broken session that was left open for a task.
        self._left_open: str | None = None
        self._cloud_ahead = timedelta(0)
        #: The first session could not be written down: after a kill nobody would know of it.
        self._unsaved: ModelOnexError | None = None
        #: Detaches the sessions before the present one, one try at a time.
        self._detaching: asyncio.Task[None] | None = None
        self._private: set[str] = set()
        self._logs = _CleanLogs(self._private)
        self._missed = 0
        self._was_connected = False
        self._delay = settings.retry_seconds

    # -- the whole run -----------------------------------------------------

    async def hold(self) -> ModelOwnComputerConnectResult:
        # First of all: from now on a disconnect finds this run, also during the first check.
        self._note(EnumOwnComputerState.CONNECTING)
        listener = asyncio.create_task(self._listen_for_stop())
        reason = EnumOwnComputerReason.DISCONNECTED
        try:
            server, key = await self._server_and_key()
            with self._logs.kept():
                self._private.update(private_words(server, key))
                while not self._stop.is_set():
                    await self._until_stopped(self._once())
        except ConnectionEndedError as ended:
            reason = ended.reason
        finally:
            listener.cancel()
            await self._drop_tasks()
            await self._let_go()
            try:
                self._note(EnumOwnComputerState.NOT_CONNECTED, reason)
            except ModelOnexError as exc:
                # The file is out of date from here on, so all that is known is said now.
                raise ModelOnexError(
                    f"{exc.message} {self._state.words(self._record)}",
                    error_code=exc.error_code,
                ) from exc
        return ModelOwnComputerConnectResult(
            reason=reason, was_connected=self._was_connected
        )

    async def _once(self) -> None:
        """One try: it returns after the wait that its failure needs."""
        why = await self._why_not_ready()
        # A server that takes one call at a time is silent while a task of the last session runs.
        if why is not None and not (self._busy() and why in _MAYBE_BUSY):
            if not self._was_connected:
                raise ConnectionEndedError(why)
            await self._let_go()
            self._note(EnumOwnComputerState.NOT_CONNECTED, why, retrying=True)
            await asyncio.sleep(self._settings.server_check_seconds)
            return
        self._note(EnumOwnComputerState.CONNECTING)
        try:
            async with self._session(model=None) as session:
                await self._prove(session)
            async with self._session(model=self._yes.model) as session:
                await self._serve(session)
        except ServerAwayError:
            return
        except ConnectionEndedError:
            raise
        except Exception as exc:
            if self._token.ended is not None:
                raise ConnectionEndedError(self._token.ended) from exc
            if exc is self._unsaved:
                raise
            logger.info(
                "not connected to the cloud (%s); trying again in %.0f seconds",
                type(exc).__name__,
                self._delay,
            )
            why = EnumOwnComputerReason.CLOUD_AWAY
            # The only SQLite file used here is the one of the deliveries.
            if _file_failed(exc):
                why = EnumOwnComputerReason.DELIVERY_FILE_DAMAGED
                if not self._was_connected:
                    raise ConnectionEndedError(why) from exc
            self._note(
                EnumOwnComputerState.NOT_CONNECTED,
                why,
                left_open=self._left_open is not None,
                retrying=True,
            )
            await asyncio.sleep(self._delay)
            self._delay = min(self._delay * 2, self._settings.retry_max_seconds)

    # -- the person's own server ------------------------------------------

    def _server(self) -> ModelOwnServer:
        """The saved server the person said yes to; ended when it was changed or removed."""
        for server in self._servers.saved():
            if (
                server.name == self._yes.server
                and self._servers.fingerprint(server, self._record.computer_id)
                == self._yes.server_fingerprint
                and self._yes.model in server.models
            ):
                return server
        # A server in a file nobody can read now was not removed.
        self._servers.check_models_file()
        raise ConnectionEndedError(EnumOwnComputerReason.SERVER_CHANGED)

    async def _server_and_key(self) -> tuple[ModelOwnServer, SecretStr | None]:
        """Read again at each look, because the person can change both while onex is connected."""
        try:
            # In a thread: a file another program holds is waited for, and the heartbeats go on.
            server = await self._asked(self._server)
            return server, await self._servers.key(server)
        except ConnectionEndedError:
            raise
        except (
            Exception
        ) as exc:  # whatever is wrong with the files, the cloud is not the cause
            logger.info("the saved servers were not read (%s)", type(exc).__name__)
            raise ConnectionEndedError(
                EnumOwnComputerReason.SETTINGS_UNREADABLE
            ) from exc

    async def _why_not_ready(self) -> EnumOwnComputerReason | None:
        try:
            server, key = await self._server_and_key()
        except ConnectionEndedError as unread:
            if unread.reason is not EnumOwnComputerReason.SETTINGS_UNREADABLE:
                raise
            return unread.reason
        self._private.update(private_words(server, key))
        return await self._asked(
            self._servers.why_not_ready,
            server,
            self._yes.model,
            key,
            self._settings.server_check_timeout_seconds,
        )

    def _busy(self) -> bool:
        """Whether the server works on a task, or has just done so: a detach would end that task before
        its answer is in the cloud. A cloud that does not take it holds this up for one call at most."""
        just = time.monotonic() - self._settings.exchange_timeout_seconds
        return bool(self._calls) or any(
            sent.since > just for sent in self._unconfirmed.values()
        )

    async def _stopped(self) -> bool:
        """Whether the connected server counts as stopped: not when it is only too busy to say."""
        # Also a call that starts or ends during the look.
        busy = self._busy()
        why = await self._why_not_ready()
        busy = busy or self._busy()
        silent = why is EnumOwnComputerReason.SERVER_SILENT
        if busy and why in _MAYBE_BUSY:
            # Some servers take one call at a time. If it did stop, the running call fails at once,
            # and the next look finds none.
            self._missed = 0
            return False
        self._missed = self._missed + 1 if silent else 0
        return why is not None and (
            not silent or self._missed >= self._settings.missed_lists
        )

    async def _is_ready(self) -> bool:
        try:
            return not await self._stopped()
        except ConnectionEndedError:
            return False

    async def _asked[T](self, call: Callable[..., T], *given: object) -> T:
        """``call`` in a thread, which can outlive the connection: its last log lines stay clean too."""

        def quietly() -> T:
            with self._logs.kept():
                return call(*given)

        return await asyncio.to_thread(quietly)

    # -- the cloud ---------------------------------------------------------

    async def _config(self, model: str | None) -> ModelGatewayForwarderConfig:
        """The forwarder's own bounds, with only the two topics a model answer needs."""
        block = yaml.safe_load(_FORWARDER_CONTRACT.read_text("utf-8"))["config"][
            "gateway_forwarder"
        ]
        topics = block["mirror_topics"]
        gateway = self._gateway.rstrip("/")
        routes = {
            block["https_ingest"]["ingest_url_ref"]: self._settings.ingest_path,
            block["https_inbound"]["pull_url_ref"]: self._settings.pull_path,
        }
        if model is None:
            # The first pull only proves the way: it need not wait for a task.
            block = {
                **block,
                "https_inbound": {**block["https_inbound"], "wait_seconds": 1},
            }
        # Moved away since the start, it is for this person only again from here on.
        with contextlib.suppress(OSError):  # SQLite then names the fault
            self._state.delivery_store.touch(mode=0o600)
            self._state.delivery_store.chmod(0o600)
        named: dict[str, object] = {
            "tenant_identity": await self._token.identity(),
            "local_transport_flavor": "lightweight",
            "https_ingest_set": _FORWARDER,
            "https_inbound_set": _FORWARDER,
            "runtime_id": self._record.computer_id,
            "dedupe_store_path": self._state.delivery_store,
            "mirror_topics": {
                "inbound": [
                    contract_topic_of_payload(_INFERENCE_CONTRACT, ModelInferenceIntent)
                ],
                # The heartbeat is the one topic the contract names both ways.
                "outbound": [
                    _ANSWERS,
                    *(t for t in topics["outbound"] if t in topics["inbound"]),
                ],
            },
        }
        if model is not None:
            named["model_endpoint_url"] = f"http://{self._settings.own_server_name}"
            named["served_models"] = [model]
        return ModelGatewayForwarderConfig.model_validate(
            ModelGatewayForwarderConfig.compose_https_legs(
                named,
                contract_name=_FORWARDER,
                load_contract_block=lambda: block,
                resolve_ref=lambda ref, _: gateway + routes[ref],
            )
        )

    def _still_counted_until(self) -> datetime:
        """The cloud counts a session this long after the last it heard of it."""
        return datetime.now(UTC) + timedelta(
            seconds=self._settings.still_counted_seconds
        )

    def _cloud_now(self) -> datetime:
        """The time by the clock that ends the sessions and the tasks; this computer's can be wrong."""
        return datetime.now(UTC) + self._cloud_ahead

    def _heard(
        self,
        request: httpx.Request,
        response: httpx.Response | None,
        asked_at: datetime,
    ) -> None:
        """Remember each session that announced the model until the cloud confirms its detach.

        It goes to the file at once: after a kill, that is all the next run knows.
        """
        asked_for = request.url.path.rpartition("/")[2]
        if asked_for not in ("attach", "heartbeat", "detach"):
            return
        took = response is not None and response.status_code == httpx.codes.OK
        asked = json.loads(request.content)
        now = datetime.now(UTC)
        if took and response is not None and asked_for != "detach":
            # An answer without a readable time leaves what is known. One that ends the session names the
            # last heartbeat before it, which can be long ago.
            with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
                said = response.json()
                if said.get("termination_reason") is None:
                    self._cloud_ahead = cloud_ahead_by(
                        datetime.fromisoformat(said["session"]["last_heartbeat_at"]),
                        asked_at=asked_at,
                        heard_at=now,
                    )
        sessions = {k: v for k, v in self._record.sessions.items() if v > now}
        noted = bool(sessions)
        if asked_for == "attach":
            # A server error can come after the cloud has opened the session.
            maybe = response is None or response.is_server_error
            if asked.get("served_models") and (took or maybe):
                name = _session_named(response) or f"unknown-{uuid.uuid4().hex}"
                sessions[name] = self._still_counted_until()
        elif took and asked["session_id"] in sessions:
            if asked_for == "detach":
                del sessions[asked["session_id"]]
            else:
                sessions[asked["session_id"]] = self._still_counted_until()
        self._record = self._record.model_copy(update={"sessions": sessions})
        # Never raised here: it would end the attach keeper, and nothing else would notice.
        try:
            self._state.write(self._record)
        except ModelOnexError as exc:
            logger.warning("%s", exc.message)
            if asked_for == "attach" and not noted:
                self._unsaved = exc
            # Else the file still names an earlier session, and the next heartbeat writes it again.
        # A session can be detached only before its own end, so the ones before this one go now. A try
        # that failed is made again at the next heartbeat.
        present = asked.get("session_id") or _session_named(response)
        idle = self._detaching is None or self._detaching.done()
        if asked_for != "detach" and took and present in sessions and idle:
            url = str(request.url).removesuffix(asked_for) + "detach"
            self._detaching = asyncio.create_task(self._detach(url, present))

    async def _leave(
        self,
        source: NodeGatewayHttpsInboundSource,
        inbound: ModelGatewayHttpsInboundConfig,
    ) -> None:
        """Detach this session, then each earlier one that no task needs."""
        await source.close()
        if self._detaching is not None:
            await asyncio.gather(self._detaching, return_exceptions=True)
        if self._left_open is None:
            await self._detach(inbound.session_url("detach"))

    async def _let_go(self) -> None:
        """Detach what was left open for a task, when no new session has done so. A try that failed is
        made again at the next look at the server, and at the end."""
        url = self._left_open
        # The last token is good enough, also when the sign-in ended in the meantime.
        self._token.closing()
        if url is not None:
            with contextlib.suppress(TimeoutError, InfraUnavailableError):
                await asyncio.wait_for(self._detach(url), self._settings.detach_seconds)

    async def _detach(self, url: str, present: str | None = None) -> None:
        """Detach every remembered session but the ``present`` one. The cloud ends a waiting task when its
        computer has no session left, and not before."""
        left = [
            name
            for name in self._record.sessions
            if name != present and not name.startswith("unknown-")
        ]
        if not left:
            return
        try:
            token = await self._token.current()
        except InfraUnavailableError:
            return  # tried again at the next heartbeat, and at the end
        async with _CloudClient(self._heard) as client:
            await asyncio.gather(
                *(
                    client.post(
                        url,
                        json={"session_id": name, "reason": "forwarder stopped"},
                        headers={"authorization": f"Bearer {token}"},
                        timeout=self._settings.detach_seconds,
                    )
                    for name in left
                ),
                return_exceptions=True,
            )

    @contextlib.asynccontextmanager
    async def _session(self, *, model: str | None) -> AsyncIterator[_Session]:
        """An opened session. Leaving it detaches, unless the cloud broke it: the cloud can have a task for
        this computer that no pull has brought yet. Then it stays until the next one is attached, until
        the next try fails too while no task runs, or until ``_let_go``."""
        self._unsaved = None
        self._token.opening()
        try:
            config = await self._config(model)
        except Exception:
            # There is no new token, so this try opens no session that could detach the broken one.
            if not self._asking:
                await self._let_go()
                self._left_open = None
            raise
        inbound, outbound = config.https_inbound, config.https_ingest
        assert inbound is not None
        assert outbound is not None
        identity = config.tenant_identity

        def client() -> httpx.AsyncClient:
            if model is None:
                return _CloudClient(self._heard)
            own = f"http://{self._settings.own_server_name}"
            return _CloudClient(
                self._heard, mounts={own: _ChosenModelOnly(model, self._is_ready)}
            )

        keeper = _Keeper(
            config=inbound,
            resolve_token=self._token.current,
            resolve_attach_token=self._token.fresh,
            client_factory=client,
            clock=self._cloud_now,
        )
        source = NodeGatewayHttpsInboundSource(
            config=inbound,
            tenant_slug=identity.tenant_slug,
            resolve_token=self._token.current,
            cursor_store=NodeGatewayPullCursor(
                path=config.dedupe_store_path,
                scope=f"{inbound.pull_url}|{identity.tenant_id}|{inbound.edge_instance}",
            ),
            client_factory=_Client,
            attach=keeper,
        )
        bus = EventBusInmemory(environment="own-computer", group="own-computer")
        container = ModelONEXContainer()
        for side in (ProtocolEventBusPublisher, ProtocolEventBusSubscriber):
            await container.service_registry.register_instance(side, bus)
        local = await resolve_gateway_container_bus(container, config)
        sender = _Client()
        opened = False
        await bus.start()
        try:
            await source.start()
            if not await self._attached(keeper, inbound.request_timeout_seconds):
                raise InfraUnavailableError("the cloud did not take the attach")
            if self._unsaved is not None:
                raise self._unsaved
            if model is not None:
                self._left_open = None  # this attach detaches the earlier ones
            opened = True
            yield _Session(
                config=config,
                keeper=keeper,
                source=source,
                ingest=_TellingIngest(
                    taken=self._confirmed,
                    given_up=self._refused,
                    config=outbound,
                    tenant_slug=identity.tenant_slug,
                    client=sender,
                    resolve_token=self._token.current,
                ),
                local=local,
                bus=bus,
                over=asyncio.Event(),
            )
        except (ServerAwayError, ConnectionEndedError):
            raise
        except Exception:
            # The first session of a try announces no model, so no task waits for it.
            if model is not None and (opened or self._asking):
                keeper.leave_open = True
                self._left_open = inbound.session_url("detach")
            elif not self._asking:
                self._left_open = None
            raise
        finally:
            self._token.closing()
            if self._stop.is_set():
                await self._drop_tasks()
            # What is not confirmed in time stays in the record, and the person is told.
            with contextlib.suppress(TimeoutError, InfraUnavailableError):
                await asyncio.wait_for(
                    self._leave(source, inbound), self._settings.detach_seconds
                )
            await local.close()
            await sender.aclose()
            await bus.close()

    async def _prove(self, session: _Session) -> None:
        """One send and one pull with no model announced: a computer that cannot answer is never offered."""
        inbound = session.config.https_inbound
        assert inbound is not None
        limit = inbound.request_timeout_seconds
        await asyncio.wait_for(
            ServiceGatewayForwarder(
                config=session.config, local_bus=session.local, cloud_bus=session.ingest
            ).publish_heartbeat(),
            limit,
        )
        # What it returns stays unread: nothing is confirmed, so the cloud gives it again. The pull
        # itself fails before this time is up when the cloud does not answer.
        await session.source.poll(
            max_messages=self._settings.first_pull_records,
            timeout_ms=int((2 * limit + 1) * 1000),
        )

    async def _serve(self, session: _Session) -> None:
        """Answer tasks until asked to stop; every other end is raised."""
        store = StoreIdempotencySqlite(session.config.dedupe_store_path)
        delivery = NodeGatewayDelivery(
            config=session.config,
            forwarder=ServiceGatewayForwarder(
                config=session.config, local_bus=session.local, cloud_bus=session.ingest
            ),
            local_consumer=session.local,
            cloud_consumer=session.source,
            idempotency_store=store,
            dead_letter=session.local,
        )

        async def take(message: ModelEventMessage) -> None:
            self._take(message)

        await store.start()
        await session.bus.subscribe(
            contract_topic_of_payload(_INFERENCE_CONTRACT, ModelInferenceIntent),
            on_message=take,
            group_id="inference",
        )
        await session.local.start()
        await delivery.start()
        try:
            self._was_connected = True
            self._delay = self._settings.retry_seconds
            self._present = session
            self._can_send.set()
            self._note(EnumOwnComputerState.CONNECTED)
            await _first_of(delivery.wait(), self._watch(session))
        finally:
            self._can_send.clear()
            session.over.set()
            await delivery.stop()
            await store.close()

    async def _watch(self, session: _Session) -> None:
        """Ends the session when the server stops, the sign-in ends or the cloud drops the computer."""
        assert session.config.https_inbound is not None
        while True:
            await asyncio.sleep(self._settings.server_check_seconds)
            if self._token.ended is not None:
                raise ConnectionEndedError(self._token.ended)
            # Once the keeper could not get a new token it holds the pulls back, so none fails. A renewal that
            # is due is tried here: its failure ends the session now and not after the wait below.
            await self._token.current()
            if await self._stopped():
                raise ServerAwayError
            if not await self._attached(
                session.keeper, session.config.https_inbound.request_timeout_seconds
            ):
                raise InfraUnavailableError("the cloud no longer holds the session")

    async def _attached(self, keeper: NodeGatewayAttachKeeper, seconds: float) -> bool:
        """Whether the cloud holds a session within ``seconds``; no wait once the sign-in has ended."""
        until = time.monotonic() + seconds
        while not await keeper.wait_attached(self._settings.stop_check_seconds):
            if self._token.ended is not None:
                raise ConnectionEndedError(self._token.ended)
            if time.monotonic() >= until:
                return False
        return True

    # -- one task ----------------------------------------------------------

    def _take(self, message: ModelEventMessage) -> None:
        envelope = ModelEventEnvelope[dict[str, object]].model_validate_json(
            message.value
        )
        intent = ModelInferenceIntent.model_validate(envelope.payload)
        if (
            intent.route != OWN_MACHINE_ROUTE
            or intent.provider != self._record.computer_id
        ):
            logger.info("a task for another computer was not answered")
            return
        waited = (self._cloud_now() - envelope.envelope_timestamp).total_seconds()
        left = intent.timeout_seconds - waited
        if left <= 0:
            logger.info("a task the cloud has already ended was not answered")
            return
        # Beside the delivery loop: a slow answer never holds back the next task.
        task = asyncio.create_task(self._answer(intent, left))
        self._asking.add(task)
        task.add_done_callback(self._asking.discard)

    async def _answer(self, intent: ModelInferenceIntent, seconds: float) -> None:
        until = time.monotonic() + seconds
        # Counted from here: the read can wait for another program, and a look must see the task.
        self._calls += 1
        try:
            try:
                server = await self._asked(self._server)
            except ConnectionEndedError:
                return  # the next look at the server ends the connection
            except Exception as exc:  # the files cannot be read now
                logger.info("a task found no saved server (%s)", type(exc).__name__)
                answer = self._no_answer(intent)
            else:
                answer = await self._asked(
                    self._servers.handle,
                    ModelOwnTask(
                        intent=intent,
                        server=server,
                        model=self._yes.model,
                        seconds=seconds,
                        failed_answer=self._settings.failed_answer,
                    ),
                )
        finally:
            self._calls -= 1
        if await self._deliver(intent, answer, until):
            return
        # The task ends now, not when its time is up.
        refused = {"error_message": self._settings.failed_answer, "content": ""}
        await self._deliver(intent, answer.model_copy(update=refused), until)

    def _no_answer(self, intent: ModelInferenceIntent) -> ModelInferenceResponseData:
        """Ends a task that the server was not asked about; the cloud need not wait for its time."""
        return ModelInferenceResponseData(
            correlation_id=intent.correlation_id,
            inference_attempt_id=intent.inference_attempt_id,
            content="",
            model_used=self._yes.model,
            llm_call_id=str(uuid.uuid4()),
            error_message=self._settings.failed_answer,
            route=intent.route,
            provider=intent.provider,
        )

    async def _deliver(
        self,
        intent: ModelInferenceIntent,
        answer: ModelInferenceResponseData,
        until: float,
    ) -> bool:
        """Send the answer until the cloud confirms it, or no longer waits for it; False when it refuses it.

        A session that breaks takes along what it was given and not yet sent. The next one gets the same
        bytes, which the cloud counts as the same record.
        """
        reply = ModelEventEnvelope[dict[str, object]](
            payload=answer.model_dump(mode="json"),
            correlation_id=intent.correlation_id,
            event_type=derive_event_type_from_topic(_ANSWERS),
        )
        name, value = str(reply.envelope_id), reply.model_dump_json().encode("utf-8")
        sent = self._unconfirmed[name] = _Unconfirmed(
            over=asyncio.Event(), since=time.monotonic()
        )
        # A task that used all its time still tells the cloud so, within the time of one call.
        limit = max(until - time.monotonic(), self._settings.exchange_timeout_seconds)
        try:
            async with asyncio.timeout(limit):
                while not sent.over.is_set():
                    await self._can_send.wait()
                    present = self._present
                    assert present is not None
                    # A session that breaks at this moment has closed its bus.
                    with contextlib.suppress(InfraUnavailableError):
                        await present.bus.publish(_ANSWERS, None, value)
                    await _first_of(sent.over.wait(), present.over.wait())
        except TimeoutError:
            logger.info("the cloud did not confirm an answer in time")
            return True
        finally:
            del self._unconfirmed[name]
        return sent.refusals < _REFUSALS

    def _on_its_way(self, value: bytes) -> _Unconfirmed | None:
        with contextlib.suppress(ValueError, KeyError, TypeError):
            return self._unconfirmed.get(json.loads(value)["envelope_id"])
        return None

    def _confirmed(self, value: bytes) -> None:
        if sent := self._on_its_way(value):
            sent.over.set()

    def _refused(self, value: bytes) -> bool:
        """Whether the cloud refused this answer for good: the first time, a new sign-in token can help."""
        sent = self._on_its_way(value)
        if sent is None:
            return False
        sent.refusals += 1
        if sent.refusals < _REFUSALS:
            return False
        logger.warning("the cloud refused an answer %d times", sent.refusals)
        sent.over.set()
        return True

    async def _drop_tasks(self) -> None:
        for task in self._asking:
            task.cancel()
        await asyncio.gather(*self._asking, return_exceptions=True)

    # -- stopping and saying so --------------------------------------------

    async def _listen_for_stop(self) -> None:
        assert self._record.run_id is not None
        while not self._stop.is_set():
            if self._state.asked_to_stop(self._record.run_id):
                self._stop.set()
            await asyncio.sleep(self._settings.stop_check_seconds)

    async def _until_stopped(self, work: Coroutine[Any, Any, None]) -> None:
        """Run ``work`` until it ends or the connection must stop; its clean-up is waited for."""
        await _first_of(work, self._stop.wait())

    def _note(
        self,
        state: EnumOwnComputerState,
        reason: EnumOwnComputerReason | None = None,
        *,
        left_open: bool = False,
        retrying: bool = False,
    ) -> None:
        now = {
            "state": state,
            "reason": reason,
            "left_open": left_open,
            "retrying": retrying,
        }
        if all(getattr(self._record, name) == value for name, value in now.items()):
            return
        self._record = self._record.model_copy(
            update={**now, "changed_at": datetime.now(UTC)}
        )
        self._state.write(self._record)
        if self._on_change is not None:
            self._on_change(self._record)


def _file_failed(error: BaseException) -> bool:
    """Whether an SQLite file stands somewhere behind ``error``: damaged, not writable, or a full disk."""
    seen: list[BaseException] = []
    now: BaseException | None = error
    while now is not None and now not in seen:  # two errors can name each other
        if isinstance(now, sqlite3.Error):
            return True
        seen.append(now)
        now = now.__cause__ or now.__context__
    return False


def _session_named(response: httpx.Response | None) -> str | None:
    """The new session's id; None when the answer was lost or cannot be read."""
    if response is None:
        return None
    try:
        return str(UUID(response.json()["session"]["session_id"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


async def _first_of(*work: Coroutine[Any, Any, Any]) -> None:
    """Until one ends; its failure is raised, and the others are stopped and waited for."""
    tasks = [asyncio.create_task(one) for one in work]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            if task in done:
                task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def private_words(server: ModelOwnServer, key: SecretStr | None) -> set[str]:
    """What no log line may hold: the address in each form a line can carry it, and the key."""
    parts = urlsplit(server.url)
    words = {server.url, parts.netloc, parts.hostname or ""}
    if key is not None:
        words.add(key.get_secret_value())
    return words - {""}


class _CleanLogs:
    """While something is ``kept``, no log line of this process holds one of ``words``, also words added later.

    The HTTP client logs every address it calls and the inference handler logs a server's own error
    text, so the words are taken out where a line is made, before any log handler reads it.
    """

    def __init__(self, words: set[str]) -> None:
        self._words = words
        self._one = threading.Lock()
        self._keepers = 0
        self._placed = False
        self._make = logging.getLogRecordFactory()
        self._quiet = self._record

    @contextlib.contextmanager
    def kept(self) -> Iterator[None]:
        """The connection and each of its model calls: the last one to end puts the logger back."""
        with self._one:
            self._keepers += 1
            if not self._placed:
                self._placed = True
                self._make = logging.getLogRecordFactory()
                logging.setLogRecordFactory(self._quiet)
        try:
            yield
        finally:
            with self._one:
                self._keepers -= 1
                # Another part of this process may have put its own on top: then this one stays below it.
                on_top = logging.getLogRecordFactory() is self._quiet
                if self._keepers == 0 and on_top:
                    self._placed = False
                    logging.setLogRecordFactory(self._make)

    def _cleaned(self, text: str) -> str:
        for word in sorted(self._words, key=len, reverse=True):
            text = text.replace(word, _HIDDEN)
        return text

    def _record(self, *args: object, **kwargs: object) -> logging.LogRecord:
        record = self._make(*args, **kwargs)
        try:
            said = record.getMessage()
        except Exception:  # a badly formed line keeps the logger's own handling
            return record
        if self._cleaned(said) != said:
            record.msg, record.args = self._cleaned(said), ()
        if record.exc_info:
            trace = logging.Formatter().formatException(record.exc_info)
            if self._cleaned(trace) != trace:
                record.exc_text, record.exc_info = self._cleaned(trace), None
        return record


def _ended(reason: EnumOwnComputerReason) -> ModelOwnComputerConnectResult:
    return ModelOwnComputerConnectResult(reason=reason, was_connected=False)


__all__ = ["HandlerOwnComputerConnect", "OwnComputerSwitch"]
