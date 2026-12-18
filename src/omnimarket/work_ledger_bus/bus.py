# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger-host and caller sides of ledger append commands (OMN-20275).

Like lab work, topics come only from the node contract, and terminals name
their command's envelope as parent. One host group and one queue worker
serialize commands; a caller joins no consumer group (OMN-21818): it reads the
two terminals ungrouped, so an append leaves nothing on the broker.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from functools import partial
from importlib import resources
from typing import Any, Protocol

import yaml
from omnibase_core.event_bus.util_consumer_group import derive_service_group_id
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.errors import ProjectionNotMaterializedError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolBusMessage,
    ProtocolLabRunBus,
    event_type_for,
)
from omnimarket.handlers.work_ledger_consume.writer_topics import (
    subscriber,
    take_together,
    take_writer_topics,
)
from omnimarket.lab_work.bus import _bytes, _subscribe, _uuid_or_none
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.models.topic_provision.model_writer_topics_template import (
    ModelWriterTopicsTemplate,
)
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
    ModelWorkLedgerTerminalRefused,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import require_ungrouped
from omnimarket.nodes.node_work_ledger_append_effect.handlers import terminal_refused
from omnimarket.nodes.node_work_ledger_append_effect.handlers.append_host_support import (
    WRITE_PATH_FAILURES,
    error_receipt,
    handle_waiting_out_retry,
    log_terminal_refused,
)
from omnimarket.nodes.node_work_ledger_bus_mirror import (
    HandlerWorkLedgerBusMirror,
    ModelWorkLedgerBusMirrorRequest,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)
from omnimarket.nodes.node_work_ledger_landing_mirror import (
    HandlerWorkLedgerLandingMirror,
)
from omnimarket.nodes.node_work_ledger_landing_mirror.models.model_work_ledger_landing_mirror import (
    ModelWorkLedgerLandingMirrorRequest,
)
from omnimarket.projection.envelope import unwrap_envelope

logger = logging.getLogger(__name__)
WORK_LEDGER_APPEND_NODE = "node_work_ledger_append_effect"
WORK_LEDGER_RUNTIME_APPEND_NODE = "node_work_ledger_runtime_append_effect"
GROUP_SERVICE = "omnimarket"
WORK_LEDGER_MIRROR_NODE = "node_work_ledger_bus_mirror"
WORK_LEDGER_DELEGATION_NODE = "node_work_ledger_delegation_mirror"
WORK_LEDGER_LANDING_NODE = "node_work_ledger_landing_mirror"


def node_contract(node: str) -> dict[str, Any]:
    """One packaged node's contract.yaml, parsed."""
    contract: dict[str, Any] = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{node}")
        .joinpath("contract.yaml")
        .read_text()
    )
    return contract


def load_work_ledger_mirror_topics() -> tuple[str, ...]:
    return tuple(node_contract(WORK_LEDGER_MIRROR_NODE)["subscriptions"]["topics"])


def load_work_ledger_delegation_topics() -> tuple[str, ...]:
    """Completed topic first, failed second, as the contract declares them."""
    dispatch = node_contract(WORK_LEDGER_DELEGATION_NODE)["runtime_dispatch"]
    return tuple(dispatch["subscribe_topics"])


def load_work_ledger_landing_topics() -> tuple[str, ...]:
    dispatch = node_contract(WORK_LEDGER_LANDING_NODE)["runtime_dispatch"]
    return tuple(dispatch["subscribe_topics"])


class ModelWorkLedgerAppendTopics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str
    success: str
    failure: str
    terminal_refused: str
    writer_command_topic_template: str
    writer_principal_pattern: str

    def writer_command_topic(self, principal: str) -> str:
        if re.fullmatch(self.writer_principal_pattern, principal) is None:
            raise ValueError(f"invalid writer principal {principal!r}")
        return self.writer_command_topic_template.format(principal=principal)


class ModelWorkLedgerAppendCommandFailure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str = "error"
    request_id: str = ""
    ledger_host: str
    error_message: str = Field(max_length=2000)


class ProtocolLedgerAppendHandler(Protocol):
    @property
    def host_name(self) -> str: ...

    def handle(
        self,
        request: ModelWorkLedgerAppendRequest,
        *,
        writer_principal: str | None = None,
    ) -> ModelWorkLedgerAppendReceipt: ...


def load_work_ledger_append_topics() -> ModelWorkLedgerAppendTopics:
    contract = node_contract(WORK_LEDGER_APPEND_NODE)
    dispatch = contract["runtime_dispatch"]
    published = {
        entry["event_type"]: entry["topic"] for entry in contract["published_events"]
    }
    writer = ModelWriterTopicsTemplate.model_validate(contract["writer_topics"])
    return ModelWorkLedgerAppendTopics(
        writer_command_topic_template=writer.topic_template(),
        writer_principal_pattern=writer.principal_pattern,
        command=dispatch["command_topic"],
        success=dispatch["terminal_events"]["success"],
        failure=dispatch["terminal_events"]["failure"],
        terminal_refused=published[ModelWorkLedgerTerminalRefused.__name__],
    )


def load_work_ledger_runtime_append_topics() -> ModelWorkLedgerAppendTopics:
    """The topics of the runtime-hosted append node, all from its contract (OMN-27843).

    The command topic is the one the node subscribes to; the two terminals are its published receipt and command failure.
    The runtime's own broker login is the writer, so there is no per-principal writer topic.
    """
    contract = node_contract(WORK_LEDGER_RUNTIME_APPEND_NODE)
    subscribed = contract["event_bus"]["subscribe_topics"]
    if len(subscribed) != 1:
        raise ValueError(
            f"{WORK_LEDGER_RUNTIME_APPEND_NODE}: expected one subscribed command topic, found {len(subscribed)}"
        )
    published = {
        entry["event_type"]: entry["topic"] for entry in contract["published_events"]
    }
    return ModelWorkLedgerAppendTopics(
        writer_command_topic_template="{principal}",
        writer_principal_pattern=".+",
        command=subscribed[0],
        success=published[ModelWorkLedgerAppendReceipt.__name__],
        failure=published["ModelWorkLedgerAppendCommandFailure"],
        terminal_refused=published["ModelWorkLedgerAppendCommandFailure"],
    )


class WorkLedgerAppendHost:
    """Serve ledger commands strictly one at a time in one consumer group."""

    def __init__(
        self,
        bus: ProtocolLabRunBus,
        handler: ProtocolLedgerAppendHandler,
        *,
        writer_principals: Iterable[str],
        operator_principal: str | None = None,
        topics: ModelWorkLedgerAppendTopics | None = None,
        mirror_retry_wait_s: float = 240.0,
        mirror_retry_poll_s: float = 1.0,
    ) -> None:
        self._mirror_retry = (mirror_retry_wait_s, mirror_retry_poll_s)
        self._bus = bus
        self._handler = handler
        self._operator_principal = operator_principal
        self._topics = topics or load_work_ledger_append_topics()
        self._writer_principals = frozenset(writer_principals)
        for principal in self._writer_principals:
            self._topics.writer_command_topic(principal)
        self._mirror = HandlerWorkLedgerBusMirror()
        self._delegation_topics = load_work_ledger_delegation_topics()
        self._delegation_mirror = HandlerWorkLedgerDelegationMirror()
        self._landing_topics = load_work_ledger_landing_topics()
        self._landing_mirror = HandlerWorkLedgerLandingMirror()
        self._queue: asyncio.Queue[
            tuple[
                ProtocolBusMessage,
                bool,
                str | None,
                str | None,
                str | None,
                asyncio.Future[None],
            ]
        ] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._unsubscribes: list[Callable[[], Awaitable[None]]] = []
        self.unserved_writer_topics: tuple[str, ...] = ()
        # One retake at a time: the consume watch and a writer-set change may both ask.
        self._resubscribing = asyncio.Lock()
        self.processed = 0

    @property
    def topics(self) -> ModelWorkLedgerAppendTopics:
        return self._topics

    # OMN-21622: serve exactly these writers' topics from now on; True when the set changed.
    # Every name is checked against the declared writer pattern before anything changes. A
    # running host retakes its subscriptions, and each group resumes from its committed offset,
    # so a command a new writer published before it was known is delivered after this returns.
    async def set_writer_principals(self, writer_principals: Iterable[str]) -> bool:
        principals = frozenset(writer_principals)
        for principal in principals:
            self._topics.writer_command_topic(principal)
        if principals == self._writer_principals:
            return False
        self._writer_principals = principals
        if self._task is not None:
            await self.resubscribe()
        return True

    @property
    def delegation_topics(self) -> tuple[str, ...]:
        return self._delegation_topics

    @property
    def landing_topics(self) -> tuple[str, ...]:
        return self._landing_topics

    @property
    def serving_topics(self) -> tuple[str, ...]:
        """Every topic the host must hold a subscription on, whether or not it holds one now."""
        topics = [
            self._topics.command,
            *(
                self._topics.writer_command_topic(principal)
                for principal in sorted(self._writer_principals)
            ),
        ]
        if self._operator_principal is not None:
            topics += [
                *load_work_ledger_mirror_topics(),
                *self._delegation_topics,
                *self._landing_topics,
            ]
        return tuple(topics)

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._worker())
        await self._subscribe_all()

    async def resubscribe(self) -> None:
        """Drop every subscription and take them again; the worker and its queue stay.

        The bus client resumes each group from its committed offsets, so a command that was published
        while the consumers were gone is delivered after this returns (OMN-20275). A subscribe that fails
        leaves no half-built set behind: the ones already taken are released before the error escapes.
        """
        async with self._resubscribing:
            await self._unsubscribe_all()
            try:
                await self._subscribe_all()
            except BaseException:
                await self._unsubscribe_all()
                raise

    async def _unsubscribe_all(self) -> None:
        unsubscribes, self._unsubscribes = self._unsubscribes, []
        for unsubscribe in unsubscribes:
            try:
                await unsubscribe()
            except Exception:  # a consumer the broker already dropped cannot be released; the new subscription replaces it
                logger.warning(
                    "work-ledger host: unsubscribe failed, continuing", exc_info=True
                )

    async def _subscribe_all(self) -> None:
        take = subscriber(self._bus, self._unsubscribes, _subscribe)
        append_group = derive_service_group_id(
            WORK_LEDGER_APPEND_NODE, service=GROUP_SERVICE
        )

        async def writers() -> None:
            # OMN-21288: a writer topic the broker cannot serve is logged and skipped, never fatal.
            self.unserved_writer_topics = await take_writer_topics(
                take, append_group, self._writer_principals, self._topics, self._enqueue
            )

        # OMN-20275: every group joins at once; one after another the last writer waited on all of them.
        enqueue = partial(self._enqueue, writer_principal=None)
        jobs = [take(self._topics.command, enqueue, append_group), writers()]
        if self._operator_principal is None:
            logger.warning(
                "work-ledger host: no operator principal, terminals not mirrored"
            )
        else:
            mirror, delegation, landing = (
                derive_service_group_id(node, service=GROUP_SERVICE)
                for node in (
                    WORK_LEDGER_MIRROR_NODE,
                    WORK_LEDGER_DELEGATION_NODE,
                    WORK_LEDGER_LANDING_NODE,
                )
            )
            for t in load_work_ledger_mirror_topics():
                jobs.append(take(t, self._enqueue_mirror, mirror))
            for t in self._delegation_topics:
                jobs.append(
                    take(
                        t,
                        partial(self._enqueue_delegation, delegation_topic=t),
                        delegation,
                    )
                )
            for t in self._landing_topics:
                jobs.append(
                    take(t, partial(self._enqueue_landing, landing_topic=t), landing)
                )
        await take_together(jobs, self._unsubscribe_all)

    async def stop(self) -> None:
        await self._unsubscribe_all()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def drain(self) -> None:
        await self._queue.join()

    async def _enqueue(
        self, message: ProtocolBusMessage, *, writer_principal: str | None
    ) -> None:
        # Handled inside the subscription callback, not handed to a queue: the bus
        # client advances the group's position when the callback returns, so a
        # command must be appended and answered first. Committing earlier is the
        # model's commit_first control, where a crash loses the command
        # (omnibase_internal tla/ledger_bus_append).
        await self._submit(message, mirror=False, writer_principal=writer_principal)

    async def _enqueue_mirror(self, message: ProtocolBusMessage) -> None:
        await self._submit(
            message, mirror=True, writer_principal=self._operator_principal
        )

    async def _enqueue_delegation(
        self, message: ProtocolBusMessage, *, delegation_topic: str
    ) -> None:
        await self._submit(
            message,
            mirror=True,
            delegation_topic=delegation_topic,
            writer_principal=self._operator_principal,
        )

    async def _enqueue_landing(
        self, message: ProtocolBusMessage, *, landing_topic: str
    ) -> None:
        await self._submit(
            message,
            mirror=True,
            landing_topic=landing_topic,
            writer_principal=self._operator_principal,
        )

    async def _submit(
        self,
        message: ProtocolBusMessage,
        *,
        mirror: bool,
        writer_principal: str | None,
        delegation_topic: str | None = None,
        landing_topic: str | None = None,
    ) -> None:
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._queue.put_nowait(
            (message, mirror, delegation_topic, landing_topic, writer_principal, done)
        )
        await done

    async def _worker(self) -> None:
        while True:
            (
                message,
                mirror,
                delegation_topic,
                landing_topic,
                writer_principal,
                done,
            ) = await self._queue.get()
            try:
                await self._process(
                    message,
                    mirror=mirror,
                    delegation_topic=delegation_topic,
                    landing_topic=landing_topic,
                    writer_principal=writer_principal,
                )
            except Exception as exc:  # fallback-ok: callback fails for redelivery; worker serves the next request
                logger.exception("work-ledger host: command processing failed")
                if not done.done():
                    # Kafka treats generic callback exceptions as bounded retry /
                    # DLQ, which can advance past a valid unit still owed a row.
                    # Use its existing persistence barrier for mirror failures.
                    done.set_exception(
                        ProjectionNotMaterializedError(
                            f"mirrored ledger row not materialized: {exc}",
                            projection_type=WORK_LEDGER_MIRROR_NODE,
                        )
                        if mirror
                        else exc
                    )
            else:
                if not done.done():
                    done.set_result(None)
            finally:
                self.processed += 1
                self._queue.task_done()

    async def _process(
        self,
        message: ProtocolBusMessage,
        *,
        writer_principal: str | None,
        mirror: bool = False,
        delegation_topic: str | None = None,
        landing_topic: str | None = None,
    ) -> None:
        if delegation_topic is not None:
            await self._process_delegation(message, delegation_topic)
            return
        if landing_topic is not None:
            await self._process_landing(message)
            return
        try:
            raw = json.loads(message.value)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            await self._publish_failure(None, "", f"unreadable command: {exc}")
            return
        if not isinstance(raw, dict):
            await self._publish_failure(None, "", "command is not an object")
            return
        command_id = _uuid_or_none(raw.get("envelope_id"))
        try:
            if command_id is None:
                await self._publish_failure(
                    None, "", "command has no valid envelope_id"
                )
                return
            if mirror:
                payload = raw.get("payload")
                if not isinstance(payload, dict):
                    await self._publish_failure(
                        command_id, "", "lab terminal has no payload"
                    )
                    return
                mapped = ModelWorkLedgerBusMirrorRequest.model_validate(
                    {
                        **payload,
                        "envelope_timestamp": raw.get("envelope_timestamp"),
                    }
                )
                request = self._mirror.handle(mapped)
            else:
                payload = raw.get("payload", raw)
                if writer_principal is None and isinstance(payload, dict):
                    # Legacy attribution fields are discarded only to answer a
                    # parsed command with an unattributed refusal.
                    payload = {
                        key: value
                        for key, value in payload.items()
                        if key not in {"principal", "signature"}
                    }
                request = ModelWorkLedgerAppendRequest.model_validate(payload)
        except ValidationError as exc:
            await self._publish_failure(
                command_id, "", f"not a ledger append request: {exc}"
            )
            return
        await self._append_and_publish(
            request, command_id, mirror=mirror, writer_principal=writer_principal
        )

    async def _process_delegation(
        self, message: ProtocolBusMessage, topic: str
    ) -> None:
        payload = unwrap_envelope(message.value)
        raw = payload.get("_envelope", {}) if payload is not None else {}
        if not isinstance(raw, dict):
            raw = {}
        command_id = _uuid_or_none(raw.get("envelope_id"))
        try:
            if payload is None:
                raise ValueError("delegation terminal is not an object")
            if (
                not any(
                    payload.get(key) is not None
                    for key in ("emitted_at", "emittedAt", "timestamp")
                )
                and raw.get("envelope_timestamp") is None
            ):
                raise ValueError("delegation terminal has no event timestamp")
            terminal = ModelDelegateSkillTerminalProjection.from_payload(payload)
            if (terminal.status == "completed") != (
                topic == self._delegation_topics[0]
            ):
                raise ValueError("delegation terminal status disagrees with topic")
            request = self._delegation_mirror.handle(terminal)
        except (ValueError, ValidationError) as exc:
            await self._publish_failure(
                command_id, "", f"invalid delegation terminal: {exc}"
            )
            return
        await self._append_and_publish(
            request, command_id, mirror=True, writer_principal=self._operator_principal
        )

    async def _process_landing(self, message: ProtocolBusMessage) -> None:
        payload = unwrap_envelope(message.value)
        raw = payload.get("_envelope", {}) if payload is not None else {}
        if not isinstance(raw, dict):
            raw = {}
        command_id = _uuid_or_none(raw.get("envelope_id"))
        try:
            if payload is None:
                raise ValueError("landing decision is not an object")
            correlation_id = _uuid_or_none(raw.get("correlation_id"))
            if correlation_id is None:
                raise ValueError("landing decision has no correlation id")
            if raw.get("envelope_timestamp") is None:
                raise ValueError("landing decision has no event timestamp")
            decision = {
                key: value for key, value in payload.items() if key != "_envelope"
            }
            mapped = self._landing_mirror.handle(
                ModelWorkLedgerLandingMirrorRequest.model_validate(
                    {
                        "decision": decision,
                        "correlation_id": correlation_id,
                        "emitted_at": raw["envelope_timestamp"],
                    }
                )
            )
        except (ValueError, ValidationError) as exc:
            await self._publish_failure(
                command_id, "", f"invalid landing decision: {exc}"
            )
            return
        if mapped.request is None:
            # An idle tick changed nothing worth a row; the offset advances.
            return
        await self._append_and_publish(
            mapped.request,
            command_id,
            mirror=True,
            writer_principal=self._operator_principal,
        )

    async def _append_and_publish(
        self,
        request: ModelWorkLedgerAppendRequest,
        command_id: uuid.UUID | None,
        *,
        mirror: bool,
        writer_principal: str | None,
    ) -> None:
        try:
            receipt = await asyncio.to_thread(
                handle_waiting_out_retry,
                self._handler.handle,
                request,
                writer_principal,
                *self._mirror_retry if mirror else (0.0, 0.0),
            )
        except (
            Exception
        ) as exc:  # fallback-ok: a handler crash is answered on the failure terminal
            await self._publish_failure(
                command_id, str(request.request_id), f"{type(exc).__name__}: {exc}"
            )
            if mirror:
                raise
            return
        # ProjectionNotMaterializedError's doctrine: content refusals advance;
        # write-path errors withhold the offset and must not publish a receipt.
        if mirror and receipt.status in WRITE_PATH_FAILURES:
            raise RuntimeError(
                f"mirrored receipt append {receipt.status}: {receipt.message}"
            )
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=receipt.model_dump(mode="json"),
            correlation_id=request.request_id,
            parent_envelope_id=command_id,
            event_type=event_type_for(self._topics.success),
        )
        await self._bus.publish(
            self._topics.success,
            str(request.request_id).encode("utf-8"),
            _bytes(envelope),
        )
        refused = terminal_refused(request, receipt, datetime.now(UTC))
        if refused is not None:
            await self._publish_terminal_refused(refused, command_id)
        if mirror and receipt.status == EnumWorkLedgerAppendStatus.REFUSED:
            logger.warning(
                "work-ledger host %s request %s refused: %s",
                receipt.ledger_host,
                receipt.request_id,
                receipt.message,
            )
            return
        logger.info(
            "work-ledger host %s request %s status=%s exit=%s lines=%s",
            receipt.ledger_host,
            receipt.request_id,
            receipt.status,
            receipt.exit_code,
            receipt.ledger_lines,
        )

    async def _publish_terminal_refused(
        self, refused: ModelWorkLedgerTerminalRefused, command_id: uuid.UUID | None
    ) -> None:
        """A refused TERMINAL leaves its CLAIM open: say so on the bus and in the log."""
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=refused.model_dump(mode="json"),
            correlation_id=refused.request_id,
            parent_envelope_id=command_id,
            event_type=event_type_for(self._topics.terminal_refused),
        )
        await self._bus.publish(
            self._topics.terminal_refused,
            str(refused.request_id).encode("utf-8"),
            _bytes(envelope),
        )
        log_terminal_refused(refused)

    async def _publish_failure(
        self, command_id: uuid.UUID | None, request_id: str, message: str
    ) -> None:
        failure = ModelWorkLedgerAppendCommandFailure(
            request_id=request_id,
            ledger_host=self._handler.host_name,
            error_message=message[-2000:],
        )
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=failure.model_dump(mode="json"),
            correlation_id=_uuid_or_none(request_id) or uuid.uuid4(),
            parent_envelope_id=command_id,
            event_type=event_type_for(self._topics.failure),
        )
        await self._bus.publish(
            self._topics.failure,
            (request_id or self._handler.host_name).encode("utf-8"),
            _bytes(envelope),
        )
        logger.warning(
            "work-ledger host %s request %s failed: %s",
            self._handler.host_name,
            request_id,
            message,
        )


class WorkLedgerAppendCaller:
    """Publish an append and await the terminal naming its command envelope."""

    def __init__(
        self,
        bus: ProtocolLabRunBus,
        *,
        topics: ModelWorkLedgerAppendTopics | None = None,
        principal: str | None = None,
        runtime: bool = False,
    ) -> None:
        """``runtime`` sends to the runtime-hosted append node (OMN-27843): its own broker login is the writer, so no principal."""
        self._bus = require_ungrouped(bus)
        if runtime:
            self._topics = topics or load_work_ledger_runtime_append_topics()
            self._command_topic = self._topics.command
        else:
            if principal is None:
                raise ValueError("a writer principal is required")
            self._topics = topics or load_work_ledger_append_topics()
            self._command_topic = self._topics.writer_command_topic(principal)
        self._pending: dict[
            uuid.UUID, asyncio.Future[tuple[str, dict[str, object]]]
        ] = {}
        self._unsubscribes: list[Callable[[], Awaitable[None]]] = []

    @property
    def topics(self) -> ModelWorkLedgerAppendTopics:
        return self._topics

    async def start(self) -> None:
        if self._unsubscribes:
            return
        # No consumer group: an append reads two terminals from the log end and leaves
        # nothing on the broker (OMN-21818; 12,907 Empty groups on the dev broker came
        # from one group per append).
        for topic in (self._topics.success, self._topics.failure):
            self._unsubscribes.append(
                await self._bus.subscribe_ungrouped(topic, self._terminal(topic))
            )

    async def stop(self) -> None:
        for unsubscribe in self._unsubscribes:
            await unsubscribe()
        self._unsubscribes.clear()

    def _terminal(self, topic: str) -> Callable[[ProtocolBusMessage], Awaitable[None]]:
        async def on_message(message: ProtocolBusMessage) -> None:
            try:
                raw = json.loads(message.value)
            except (UnicodeDecodeError, json.JSONDecodeError):
                return
            if not isinstance(raw, dict):
                return
            parent = _uuid_or_none(raw.get("parent_envelope_id"))
            future = self._pending.get(parent) if parent is not None else None
            if future is not None and not future.done():
                future.set_result((topic, raw))

        return on_message

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float = 60.0
    ) -> ModelWorkLedgerAppendReceipt:
        await self.start()
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=request.model_dump(mode="json"),
            correlation_id=request.request_id,
            event_type=event_type_for(self._command_topic),
        )
        future: asyncio.Future[tuple[str, dict[str, object]]] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending[envelope.envelope_id] = future
        try:
            await self._bus.publish(
                self._command_topic,
                request.ledger_id.encode("utf-8"),
                _bytes(envelope),
            )
            topic, raw = await asyncio.wait_for(future, timeout=timeout_s)
        finally:
            self._pending.pop(envelope.envelope_id, None)
        payload = raw.get("payload")
        if topic == self._topics.failure or not isinstance(payload, dict):
            message = (
                str(payload.get("error_message", ""))
                if isinstance(payload, dict)
                else "no payload"
            )
            host = (
                str(payload.get("ledger_host", "")) if isinstance(payload, dict) else ""
            )
            return error_receipt(
                request, f"ledger host failure terminal: {message}", host
            )
        try:
            return ModelWorkLedgerAppendReceipt.model_validate(payload)
        except ValidationError as exc:
            return error_receipt(request, f"unreadable receipt: {exc}", "")
