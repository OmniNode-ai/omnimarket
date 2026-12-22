# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One inference request answered by a tenant's own machine (OMN-28107).

The cloud cannot call the machine. The request is written on the tenant's own topic, addressed to the machine, and the
machine takes it through its own connection and answers on the tenant's own response topic. This call waits for that
answer and ends in one of four ways: the machine's answer, or a named error when the machine is not attached, says
nothing inside the time limit, or fails. It never asks anyone else.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol, cast

from omnibase_core.models.core.model_envelope_metadata import ModelEnvelopeMetadata
from omnibase_core.models.delegation.wire import (
    EnumCredentialSource,
    ModelInferenceIntent,
    ModelInferenceResponseData,
)
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.protocols.event_bus import ProtocolEventBusPublisher
from omnibase_infra.event_bus.models import ModelEventHeaders
from omnibase_infra.utils.util_topic_event_type import derive_event_type_from_topic
from pydantic import ValidationError

from omnimarket.handlers.tenant_runtime_sessions import (
    SessionRuntimeDirectory,
    session_event,
)
from omnimarket.models.model_bus_record import ModelBusRecord
from omnimarket.models.model_own_machine import (
    ERROR_FAILED,
    ERROR_OFFLINE,
    ERROR_SILENT_PAST_LIMIT,
)
from omnimarket.models.model_runtime_session_event import ModelRuntimeSessionEvent
from omnimarket.models.model_tenant_machine_model import OWN_MACHINE_ROUTE
from omnimarket.nodes.node_gateway_batch_ingest_effect.topic_rules import wire_topic
from omnimarket.nodes.node_gateway_batch_pull_effect.overlay import (
    ModelBatchPullSettings,
    load_settings,
)
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

logger = logging.getLogger(__name__)

# What the machine says of its answer. Who gave it, for whom and how long it took are the cloud's own facts.
_ANSWER_FIELDS = (
    "content",
    "model_used",
    "llm_call_id",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "response_contract_evidence",
)


class ProtocolRuntimeBusPublisher(Protocol):
    """The publish call of the runtime's bus with the header model it accepts; it refuses the core header model."""

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: ModelEventHeaders
    ) -> None: ...


class OwnMachineCallError(Exception):
    """The call ended with no answer; the text is the named error the request ends with."""


class OwnMachineCall:
    """Sends an inference request to the tenant machine its route names and waits for that machine's answer."""

    def __init__(
        self,
        *,
        reader: ProtocolBusRecordReader,
        publisher: ProtocolRuntimeBusPublisher,
        settings: ModelBatchPullSettings,
        request_topic: str,
    ) -> None:
        self._reader = reader
        self._publisher = publisher
        self._settings = settings
        self._request_topic = request_topic
        self._directory = SessionRuntimeDirectory(
            reader, topic=settings.session_topic, window_s=settings.attached_window_s
        )

    async def answer(
        self, intent: ModelInferenceIntent, limit_s: float
    ) -> dict[str, object]:
        """What the machine said, or ``OwnMachineCallError``; the caller holds the time limit."""
        session = await self._session(intent)
        if session is None:
            raise OwnMachineCallError(ERROR_OFFLINE)
        # One limit back, so a request delivered again finds the answer its first delivery got, and so a door whose
        # clock is a little behind this one is still heard. The attempt id keeps an older answer out.
        since = datetime.now(UTC) - timedelta(seconds=limit_s)
        answers = wire_topic(session.tenant_slug, self._settings.response_topic)
        given = self._given(intent, await self._reader.read_since(answers, since))
        if given is not None:
            return given
        await self._publish(intent, session)
        while True:
            # The read is opened again after each wait, because a topic the broker did not hold when a read opened
            # stays empty for the life of that read.
            reopen_at = time.monotonic() + self._settings.max_wait_s
            async with self._reader.open_since(
                (answers, self._settings.session_topic), since
            ) as held:
                while (wait_s := reopen_at - time.monotonic()) > 0:
                    records = await held.poll(
                        max_records=self._settings.scan_records, wait_s=wait_s
                    )
                    given = self._given(intent, records)
                    if given is None and self._names_machine(intent, records):
                        given = await self._last_word_if_gone(intent, answers, since)
                    if given is not None:
                        return given
            # A machine that stopped without saying so has no event to read; its session only grows old.
            given = await self._last_word_if_gone(intent, answers, since)
            if given is not None:
                return given

    async def _last_word_if_gone(
        self, intent: ModelInferenceIntent, answers: str, since: datetime
    ) -> dict[str, object] | None:
        """None while the machine is attached; once it is not, the answer it gave before it left, or the named error."""
        if await self._session(intent) is not None:
            return None
        given = self._given(intent, await self._reader.read_since(answers, since))
        if given is None:
            raise OwnMachineCallError(ERROR_OFFLINE)
        return given

    async def _session(
        self, intent: ModelInferenceIntent
    ) -> ModelRuntimeSessionEvent | None:
        if not intent.tenant_id or not intent.provider:
            return None
        return await self._directory.session_of(intent.tenant_id, intent.provider)

    @staticmethod
    def _names_machine(
        intent: ModelInferenceIntent, records: Iterable[ModelBusRecord]
    ) -> bool:
        events = (session_event(record.value) for record in records)
        return any(
            event is not None
            and event.tenant_id == intent.tenant_id
            and event.edge_instance_id == intent.provider
            for event in events
        )

    async def _publish(
        self, intent: ModelInferenceIntent, session: ModelRuntimeSessionEvent
    ) -> None:
        topic = wire_topic(session.tenant_slug, self._request_topic)
        now = datetime.now(UTC)
        # The machine refuses a request whose envelope does not name its own tenant and login.
        envelope = ModelEventEnvelope[object](
            payload=intent.model_dump(mode="json"),
            correlation_id=intent.correlation_id,
            envelope_timestamp=now,
            event_type=derive_event_type_from_topic(self._request_topic),
            tenant_id=intent.tenant_id,
            metadata=ModelEnvelopeMetadata(
                tags={
                    "source_tenant_id": session.tenant_id,
                    "source_tenant_principal_id": session.principal_id,
                }
            ),
        )
        await self._publisher.publish(
            topic,
            None,
            envelope.model_dump_json().encode("utf-8"),
            ModelEventHeaders(
                source="llm-delegation-call",
                event_type=topic,
                timestamp=now,
                correlation_id=intent.correlation_id,
                destination=session.edge_instance_id,
            ),
        )
        logger.info(
            "own machine call sent: correlation_id=%s machine=%s",
            intent.correlation_id,
            session.edge_instance_id,
        )

    @staticmethod
    def _given(
        intent: ModelInferenceIntent, records: Iterable[ModelBusRecord]
    ) -> dict[str, object] | None:
        """The answer of the addressed machine to this attempt, when one of ``records`` is it.

        The records come from the tenant's own response topic, which no other tenant can write.
        """
        for record in records:
            said = _payload(record.value)
            if (
                said.get("correlation_id") != str(intent.correlation_id)
                or said.get("route") != OWN_MACHINE_ROUTE
                or said.get("provider") != intent.provider
                or (
                    intent.inference_attempt_id is not None
                    and said.get("inference_attempt_id")
                    != str(intent.inference_attempt_id)
                )
            ):
                continue
            if said.get("error_message"):
                raise OwnMachineCallError(ERROR_FAILED)
            return {name: said[name] for name in _ANSWER_FIELDS if name in said}
        return None


def _payload(value: bytes) -> dict[str, object]:
    try:
        payload = json.loads(value)["payload"]
    except (ValueError, KeyError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _response(
    intent: ModelInferenceIntent, said: dict[str, object], latency_ms: int
) -> ModelInferenceResponseData:
    return ModelInferenceResponseData.model_validate(
        {
            **said,
            "correlation_id": intent.correlation_id,
            "inference_attempt_id": intent.inference_attempt_id,
            "tenant_id": intent.tenant_id,
            "route": OWN_MACHINE_ROUTE,
            "provider": intent.provider,
            "credential_source": EnumCredentialSource.NONE,
            "latency_ms": latency_ms,
        }
    )


async def _call(container: ModelONEXContainer, request_topic: str) -> OwnMachineCall:
    """The call over the bus and the bus record reader ``container`` holds, with the batch pull node's topics and waits."""
    reader: type[object] = ProtocolBusRecordReader
    publisher: type[object] = ProtocolEventBusPublisher
    return OwnMachineCall(
        reader=cast(
            "ProtocolBusRecordReader", await container.get_service_async(reader)
        ),
        publisher=cast(
            "ProtocolRuntimeBusPublisher", await container.get_service_async(publisher)
        ),
        settings=await asyncio.to_thread(load_settings),
        request_topic=request_topic,
    )


async def ask_own_machine(
    intent: ModelInferenceIntent,
    *,
    container: ModelONEXContainer,
    request_topic: str,
    limit_s: float,
) -> ModelInferenceResponseData:
    """The machine's answer, or a response whose error is one of the named ends, never later than ``limit_s``."""
    started = time.monotonic()
    said: dict[str, object] = {}
    error = ""
    try:
        async with asyncio.timeout(limit_s):
            call = await _call(container, request_topic)
            said = await call.answer(intent, limit_s)
    except TimeoutError:
        error = ERROR_SILENT_PAST_LIMIT
    except OwnMachineCallError as exc:
        error = str(exc)
    except Exception:
        logger.exception(
            "own machine call failed: correlation_id=%s", intent.correlation_id
        )
        error = ERROR_FAILED
    latency_ms = int((time.monotonic() - started) * 1000)
    if not error:
        try:
            return _response(intent, said, latency_ms)
        except ValidationError as exc:
            logger.warning(
                "own machine answer is not an inference response: correlation_id=%s fields=%s",
                intent.correlation_id,
                sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]}),
            )
            error = ERROR_FAILED
    logger.warning(
        "own machine call ended: correlation_id=%s machine=%s error=%s",
        intent.correlation_id,
        intent.provider,
        error,
    )
    failed: dict[str, object] = {
        "content": "",
        "model_used": intent.model,
        "error_message": error,
    }
    return _response(intent, failed, latency_ms)


__all__ = ["OwnMachineCall", "ask_own_machine"]
