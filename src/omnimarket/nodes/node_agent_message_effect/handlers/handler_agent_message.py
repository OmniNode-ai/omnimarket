# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Effect handler: send and read agent messages on the one declared topic.

The topic and the read budget come from this node's contract; no topic string is spelled here. ``send``
validates the message, then hands one event to the emit effect (the durable spool, drained to the declared
broker); an invalid message is refused with a typed result and nothing reaches the emitter. ``read`` takes the
topic from its oldest record to the end offsets it had when the read began and returns the typed messages for
the recipient, oldest first. A read that does not reach those offsets within the budget is refused: it never
answers with part of the topic. Before either, every call asks the settings store whether agent messages are stopped.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from importlib import resources
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.enums.enum_agent_message_operation import EnumAgentMessageOperation
from omnimarket.enums.enum_agent_message_refusal import EnumAgentMessageRefusal
from omnimarket.enums.enum_agent_message_verification_reason import (
    EnumAgentMessageVerificationReason,
)
from omnimarket.handlers.agent_message.signature import sign_message
from omnimarket.handlers.agent_message.verifier import (
    AgentMessageVerificationError,
    AgentMessageVerifier,
    PerReadSenderMemo,
    classify_validation_error,
    validation_detail,
)
from omnimarket.handlers.bus_binding.node_broker import NodeBrokerResolutionError
from omnimarket.models.agent_message.model_agent_message import ModelAgentMessage
from omnimarket.models.agent_message.model_agent_message_rejection import (
    ModelAgentMessageRejection,
)
from omnimarket.models.agent_message.model_agent_message_request import (
    ModelAgentMessageRequest,
)
from omnimarket.models.agent_message.model_agent_message_result import (
    ModelAgentMessageResult,
)
from omnimarket.models.agent_message.model_agent_messaging_stop import (
    ModelAgentMessagingStop,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
)
from omnimarket.nodes.node_agent_message_effect.protocols import (
    ProtocolAgentMessageBus,
    ProtocolAgentMessageDirectory,
    ProtocolAgentMessageEmitter,
    ProtocolAgentSigningKeys,
)
from omnimarket.nodes.node_event_emit_effect import ModelEmitRequest
from omnimarket.protocols.protocol_bus_record_reader import BusReadUnavailableError

EVENT_TYPE = "agent.message"
_WIRE_FIELDS = (
    "from",
    "to",
    "thread",
    "kind",
    "text",
    "sent_at",
    "platform",
    "target_message_id",
    "message_id",
    "message_schema_version",
    "sender_proof",
)
SCHEMA_VERSION = 1
RECIPIENT_ALL = "all"


def _principal_name(principal: str) -> str:
    """A broker principal without its ``User:`` prefix, so ``User:x`` and ``x`` name the same login."""
    return principal.removeprefix("User:")


def load_contract() -> dict[str, Any]:
    loaded = yaml.safe_load(
        resources.files("omnimarket.nodes.node_agent_message_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    if not isinstance(loaded, dict):
        raise ValueError("node_agent_message_effect contract.yaml is not a mapping")
    return loaded


def message_event_id(message: ModelAgentMessage) -> str:
    """The event id: stable across retries, so a retry of the same message keeps one spool record.

    A message with a ``message_id`` hashes that id alone (its ``sent_at`` is re-stamped by a retry and must not
    change the id). A legacy message with none keeps the content hash of the whole wire message.
    """
    if message.message_id is not None:
        return hashlib.sha256(
            f"agent-message:{message.message_id}".encode()
        ).hexdigest()
    wire = message.model_dump(mode="json", by_alias=True, exclude_none=True)
    return hashlib.sha256(
        json.dumps(wire, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def decode_message(value: bytes) -> ModelAgentMessage:
    """One topic record as a typed message; ``AgentMessageVerificationError`` (a ValueError) when it is not one."""
    try:
        decoded = json.loads(value)
    except ValueError as exc:
        raise AgentMessageVerificationError(
            EnumAgentMessageVerificationReason.MALFORMED_MESSAGE, "record is not JSON"
        ) from exc
    if not isinstance(decoded, dict):
        raise AgentMessageVerificationError(
            EnumAgentMessageVerificationReason.MALFORMED_MESSAGE,
            "record is not an object",
        )
    payload = decoded.get("payload", decoded)
    if not isinstance(payload, dict):
        raise AgentMessageVerificationError(
            EnumAgentMessageVerificationReason.MALFORMED_MESSAGE,
            "payload is not an object",
        )
    try:
        return ModelAgentMessage.model_validate(
            {key: payload[key] for key in _WIRE_FIELDS if key in payload}
        )
    except ValidationError as exc:
        raise AgentMessageVerificationError(
            classify_validation_error(exc), validation_detail(exc)
        ) from exc


class HandlerAgentMessage:
    """Send one agent message, or read the messages addressed to one recipient."""

    def __init__(
        self,
        *,
        emitter: ProtocolAgentMessageEmitter | None = None,
        bus: ProtocolAgentMessageBus | None = None,
        bus_factory: Callable[[], ProtocolAgentMessageBus] | None = None,
        registry: ProtocolAgentMessageDirectory | None = None,
        signing_keys: ProtocolAgentSigningKeys | None = None,
        login_principal: Callable[[], str | None] | None = None,
        read_budget_seconds: float | None = None,
    ) -> None:
        contract = load_contract()
        self._topic: str = contract["event_bus"]["publish_topics"][0]
        subscription = contract["caller_subscription"]
        if subscription["topics"] != [self._topic]:
            raise ValueError("agent message contract: read and publish topics differ")
        self._read_budget = float(
            read_budget_seconds
            if read_budget_seconds is not None
            else subscription["read_budget_seconds"]
        )
        layout = contract["message_contract"]["settings_store"]
        self._stop_row = (layout["policy_folder"], layout["messaging_stopped_name"])
        self._marker_row = (layout["policy_folder"], layout["messaging_marker_name"])
        self._emitter = emitter
        self._bus = bus
        self._bus_factory = bus_factory
        self._registry = registry
        self._signing_keys = signing_keys
        self._login_principal = login_principal
        self._directory_owned = registry is None

    async def handle(
        self, request: ModelAgentMessageRequest
    ) -> ModelAgentMessageResult:
        stopped = await self._stop_refusal(request.operation)
        if stopped is not None:
            return stopped
        if request.operation is EnumAgentMessageOperation.SEND:
            return await self._send(request)
        return await self._read(request)

    async def _stop_refusal(
        self, operation: EnumAgentMessageOperation
    ) -> ModelAgentMessageResult | None:
        """The refusal of a call while messages are stopped, or None; asked on every call, no answer is kept.

        The row stops messages by being there, whatever its value: a damaged value must never read as "go". Only a
        value that parses is repeated. No stop row means "go" only beside the marker row: a host that reads the wrong
        folder, environment or store finds neither, unless that store has a marker of its own.
        """
        try:
            store = self._resolve_directory().store
            row = await store.resolve(*self._stop_row)
            marker = (
                await store.resolve(*self._marker_row)
                if row.outcome is EnumSecretStoreOutcome.NOT_FOUND
                else None
            )
        except (
            Exception
        ) as exc:  # effect boundary: no answer is never taken for "not stopped"
            # The type only: the message may quote a file or a value.
            return self._stop_unknown(operation, type(exc).__name__)
        if marker is not None:
            if marker.outcome is EnumSecretStoreOutcome.RESOLVED:
                return None
            return self._stop_unknown(
                operation, f"marker row {self._marker_row[1]}: {marker.outcome.value}"
            )
        if row.outcome is not EnumSecretStoreOutcome.RESOLVED or row.value is None:
            return self._stop_unknown(operation, row.outcome.value)
        try:
            stop = ModelAgentMessagingStop.model_validate_json(
                row.value.get_secret_value()
            )
        except ValidationError:
            why = "agent messages are stopped; the stop row does not say by whom or why in a readable form"
        else:
            why = f"agent messages were stopped by {stop.by} at {stop.at.isoformat()}: {stop.reason}"
        return self._refuse(operation, EnumAgentMessageRefusal.MESSAGING_STOPPED, why)

    def _stop_unknown(
        self, operation: EnumAgentMessageOperation, cause: str
    ) -> ModelAgentMessageResult:
        return self._refuse(
            operation,
            EnumAgentMessageRefusal.STOP_STATE_UNKNOWN,
            f"the settings store did not say whether agent messages are stopped ({cause})",
        )

    def _resolve_directory(self) -> ProtocolAgentMessageDirectory:
        """The injected registry, or the settings store's when none was injected (which also supplies the keys)."""
        if self._registry is None:
            from omnimarket.nodes.node_agent_message_effect.container.container_agent_message_effect import (
                create_directory,
            )

            directory = create_directory()
            self._registry = directory
            if self._directory_owned and self._signing_keys is None:
                self._signing_keys = directory
        return self._registry

    def _refuse(
        self,
        operation: EnumAgentMessageOperation,
        refusal: EnumAgentMessageRefusal,
        detail: str,
        reason: EnumAgentMessageVerificationReason | None = None,
    ) -> ModelAgentMessageResult:
        return ModelAgentMessageResult(
            operation=operation,
            accepted=False,
            refusal=refusal,
            detail=detail,
            reason=reason,
        )

    def _authenticated_login(self) -> str | None:
        """The broker principal this login publishes as: injected, else the declared broker's SASL user."""
        if self._login_principal is not None:
            return self._login_principal()
        from omnimarket.nodes.node_agent_message_effect.container.container_agent_message_effect import (
            declared_login_principal,
        )

        return declared_login_principal()

    async def _check_login_owns_sender(self, message: ModelAgentMessage) -> None:
        """Refuse a declared sender whose registered principal is not the login that is sending.

        The registry row (settings store) names the broker principal each agent name publishes as; the login's own
        principal is the one its broker credential authenticates as. A sender with no registry row is left to the
        existing unknown-sender path, and a login that declares no principal (no SASL user) cannot be compared.
        """
        login = self._authenticated_login()
        if login is None:
            return
        registered = await self._resolve_directory().lookup(message.sender)
        if registered is None:
            return
        if _principal_name(registered.principal) != _principal_name(login):
            raise AgentMessageVerificationError(
                EnumAgentMessageVerificationReason.SENDER_MISMATCH,
                f"{message.sender!r} is registered to {registered.principal!r}; "
                f"this login publishes as {login!r}",
            )

    async def _sign(self, message: ModelAgentMessage) -> ModelAgentMessage:
        """Fix the id and version, then sign with the key this host holds for the declared sender.

        A caller that sent no ``message_id`` gets the content hash of the message as its id, so an identical resend
        keeps one id; a caller that chose an id keeps it across retries whatever ``sent_at`` is re-stamped to.

        A sender this host holds no key for goes out in the legacy shape while the cutover allows it, and is
        refused as an unknown sender once it does not.
        """
        message = message.model_copy(
            update={
                "message_id": message.message_id or message_event_id(message),
                "message_schema_version": message.message_schema_version
                or SCHEMA_VERSION,
            }
        )
        if message.sender_proof is not None:
            return message
        await self._check_login_owns_sender(message)
        registry = self._resolve_directory()
        keys = self._signing_keys
        key = await keys.signing_key(message.sender) if keys is not None else None
        if key is not None:
            return message.model_copy(
                update={"sender_proof": sign_message(message, key)}
            )
        if keys is not None and not await registry.accepts_legacy():
            raise AgentMessageVerificationError(
                EnumAgentMessageVerificationReason.UNKNOWN_SENDER,
                f"this host holds no signing key for {message.sender!r}",
            )
        return message

    async def _send(self, request: ModelAgentMessageRequest) -> ModelAgentMessageResult:
        operation = EnumAgentMessageOperation.SEND
        try:
            message = ModelAgentMessage.model_validate(request.message)
        except ValidationError as exc:
            return self._refuse(
                operation,
                EnumAgentMessageRefusal.INVALID_MESSAGE,
                validation_detail(exc),
                classify_validation_error(exc),
            )
        try:
            message = await self._sign(message)
        except AgentMessageVerificationError as exc:
            return self._refuse(
                operation,
                EnumAgentMessageRefusal.INVALID_MESSAGE,
                exc.detail,
                exc.reason,
            )
        except (
            Exception
        ) as exc:  # effect boundary: an unreadable store or key is a typed result
            return self._refuse(
                operation, EnumAgentMessageRefusal.PUBLISH_FAILED, repr(exc)
            )
        event_id = message_event_id(message)
        try:
            if self._emitter is None:
                from omnimarket.nodes.node_agent_message_effect.container.container_agent_message_effect import (
                    create_emitter,
                )

                self._emitter = create_emitter()
            emitted = self._emitter.handle(
                ModelEmitRequest(
                    event_type=EVENT_TYPE,
                    payload={
                        **message.model_dump(
                            mode="json", by_alias=True, exclude_none=True
                        ),
                        "event_id": event_id,
                    },
                    correlation_id=event_id,
                    event_id=event_id,
                )
            )
        except NodeBrokerResolutionError as exc:
            return self._refuse(
                operation, EnumAgentMessageRefusal.BROKER_NOT_DECLARED, str(exc)
            )
        except (
            Exception
        ) as exc:  # effect boundary: any spool or publish refusal is a typed result
            return self._refuse(
                operation, EnumAgentMessageRefusal.PUBLISH_FAILED, repr(exc)
            )
        return ModelAgentMessageResult(
            operation=operation,
            accepted=True,
            published=emitted.published,
            topic=self._topic,
            event_id=event_id,
        )

    async def _read(self, request: ModelAgentMessageRequest) -> ModelAgentMessageResult:
        operation = EnumAgentMessageOperation.READ
        try:
            bus = self._bus
            if bus is None:
                factory = self._bus_factory
                if factory is None:
                    from omnimarket.nodes.node_agent_message_effect.container.container_agent_message_effect import (
                        create_bus,
                    )

                    factory = create_bus
                bus = factory()
        except NodeBrokerResolutionError as exc:
            return self._refuse(
                operation, EnumAgentMessageRefusal.BROKER_NOT_DECLARED, str(exc)
            )
        try:
            records = await self._scan(bus)
        except NodeBrokerResolutionError as exc:
            return self._refuse(
                operation, EnumAgentMessageRefusal.BROKER_NOT_DECLARED, str(exc)
            )
        except Exception as exc:  # effect boundary: a failed scan is a typed result, never a partial answer
            return self._refuse(
                operation,
                EnumAgentMessageRefusal.READ_FAILED,
                f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}",
            )
        try:
            return await self._select(request, records)
        except Exception as exc:  # effect boundary: an unreadable registry fails the read, never a partial answer
            return self._refuse(
                operation,
                EnumAgentMessageRefusal.READ_FAILED,
                f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}",
            )

    async def _select(
        self, request: ModelAgentMessageRequest, records: list[bytes]
    ) -> ModelAgentMessageResult:
        """Decode every record, keep those for the recipient, and return only the ones whose sender verifies."""
        verifier = AgentMessageVerifier(PerReadSenderMemo(self._resolve_directory()))
        matched: dict[str, ModelAgentMessage] = {}
        rejections: list[ModelAgentMessageRejection] = []
        skipped = 0
        unverified = 0
        for value in records:
            try:
                message = decode_message(value)
            except AgentMessageVerificationError as exc:
                skipped += 1
                rejections.append(
                    ModelAgentMessageRejection(reason=exc.reason, detail=exc.detail)
                )
                continue
            if message.to not in (request.to, RECIPIENT_ALL):
                continue
            if request.thread is not None and message.thread != request.thread:
                continue
            if request.since is not None and message.sent_at < request.since:
                continue
            try:
                verified = await verifier.verify(message)
            except AgentMessageVerificationError as exc:
                rejections.append(
                    ModelAgentMessageRejection(
                        reason=exc.reason,
                        detail=exc.detail,
                        sender=message.sender,
                        message_id=message.message_id,
                        thread=message.thread,
                    )
                )
                continue
            event_id = message_event_id(message)
            if event_id not in matched and not verified:
                unverified += 1
            matched.setdefault(event_id, message)
        ordered = sorted(matched.values(), key=lambda m: m.sent_at)
        return ModelAgentMessageResult(
            operation=EnumAgentMessageOperation.READ,
            accepted=True,
            topic=self._topic,
            messages=tuple(ordered[-request.limit :]),
            skipped=skipped,
            unverified=unverified,
            rejections=tuple(rejections),
        )

    async def _scan(self, bus: ProtocolAgentMessageBus) -> list[bytes]:
        """Every record the topic held when the read began, or ``BusReadUnavailableError`` saying it did not finish."""
        try:
            async with asyncio.timeout(self._read_budget):
                return await bus.read_to_end(self._topic)
        except TimeoutError as exc:
            raise BusReadUnavailableError(
                f"the read did not finish: {self._topic} was not read to its end offset "
                f"within {self._read_budget:g}s"
            ) from exc
        except BusReadUnavailableError as exc:
            raise BusReadUnavailableError(f"the read did not finish: {exc}") from exc


__all__: list[str] = [
    "EVENT_TYPE",
    "HandlerAgentMessage",
    "decode_message",
    "message_event_id",
]
