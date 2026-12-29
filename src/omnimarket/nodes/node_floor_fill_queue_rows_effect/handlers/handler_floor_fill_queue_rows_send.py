# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill's conditional store for a host that holds no store address: each row goes over the bus (OMN-25590).

``node_floor_fill_queue_rows_effect`` on the runtime reads and writes the rows. The request and its answer travel
through ``WorkLedgerAppendCaller``, on the topics this node's contract declares. A node that crashes is answered by
the runtime on the failure topic, naming the command's correlation and no envelope, so this handler reads that reply
itself. A row with no answer within the settings' time limit, or with a refusal, is an unreadable store: never an
absent row and never a stored one.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Mapping

from omnibase_core.utils.util_run_coro_sync import run_coro_sync
from omnibase_infra.errors import InfraConnectionError
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolBusMessage
from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.floor_fill_queue_rows import (
    ModelFloorFillQueueRowsRequest,
    ModelFloorFillQueueRowsResult,
    ModelFloorFillQueueRowsSendSettings,
    ModelQueueRowWrite,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ModelStateRead,
)
from omnimarket.work_ledger_bus.bus import (
    ModelWorkLedgerAppendTopics,
    WorkLedgerAppendCaller,
    node_contract,
)

NODE = "node_floor_fill_queue_rows_effect"


class HandlerFloorFillQueueRowsSend:
    """One queue rows request sent to the runtime, and the fill's state store built on that."""

    def handle(
        self, request: ModelFloorFillQueueRowsRequest
    ) -> ModelFloorFillQueueRowsResult:
        environ = process_environment()
        try:
            settings_store, _ = declared_source.resolve_declared_or_lane_store(
                NODE, environ
            )
            settings = load_store_setting(
                NODE,
                ModelFloorFillQueueRowsSendSettings,
                environ,
                store=settings_store,
            )
        except NodeOverlayError as exc:
            return self._refused(request, f"queue-rows-settings-unreadable:{exc}")
        try:
            topic, envelope, completed = run_coro_sync(
                self._send(request, settings.answer_timeout_seconds, environ)
            )
        except TimeoutError:
            return self._refused(
                request,
                f"queue-rows-no-answer: no reply within {settings.answer_timeout_seconds:g}s;"
                " not stored as far as this host knows, re-send the line",
            )
        except (LabRunBusError, InfraConnectionError, OSError) as exc:
            return self._refused(
                request,
                f"queue-rows-bus-unavailable:{type(exc).__name__}: {exc}; re-send the line",
            )
        payload = envelope.get("payload")
        if topic != completed:
            return self._refused(request, f"queue-rows-node-failed:{payload}")
        try:
            return ModelFloorFillQueueRowsResult.model_validate(payload)
        except ValidationError as exc:
            return self._refused(request, f"queue-rows-unreadable-answer:{exc}")

    async def _send(
        self,
        request: ModelFloorFillQueueRowsRequest,
        timeout_seconds: float,
        environ: Mapping[str, str],
    ) -> tuple[str, dict[str, object], str]:
        """The answering topic, its envelope and the topic a completed answer arrives on."""
        contract = node_contract(NODE)
        command = str(contract["event_bus"]["subscribe_topics"][0])
        published = {
            entry["event_type"]: str(entry["topic"])
            for entry in contract["published_events"]
        }
        completed = published["ModelFloorFillQueueRowsResult"]
        failed = published["ModelFloorFillQueueRowsCommandFailure"]
        # This command topic is the node's own, not a per-writer one: the template holds no field.
        topics = ModelWorkLedgerAppendTopics(
            command=command,
            success=completed,
            failure=failed,
            terminal_refused=failed,
            writer_command_topic_template=command,
            writer_principal_pattern=".+",
        )
        async with open_lane_bus(
            bus="kafka",
            lane=str(contract["sender"]["bus_lane"]),
            kafka_bootstrap=None,
            root=workspace_root(environ),
        ) as bus:
            caller = WorkLedgerAppendCaller(bus, topics=topics, principal=NODE)
            crashed: asyncio.Future[dict[str, object]] = (
                asyncio.get_running_loop().create_future()
            )

            async def on_failure(message: ProtocolBusMessage) -> None:
                reply = self._crash_reply(message.value, request.request_id, command)
                if reply is not None and not crashed.done():
                    crashed.set_result(reply)

            unsubscribe = await bus.subscribe_ungrouped(failed, on_failure)
            answered = asyncio.ensure_future(
                caller.exchange(request, str(request.request_id), timeout_seconds)
            )
            try:
                await asyncio.wait(
                    (answered, crashed), return_when=asyncio.FIRST_COMPLETED
                )
                topic, envelope = (
                    (failed, crashed.result()) if crashed.done() else answered.result()
                )
            finally:
                answered.cancel()
                await asyncio.gather(answered, return_exceptions=True)
                await unsubscribe()
                await caller.stop()
        return topic, envelope, completed

    @staticmethod
    def _crash_reply(
        value: bytes, request_id: uuid.UUID, command: str
    ) -> dict[str, object] | None:
        """The envelope when it is the runtime's failure reply to this request's command."""
        try:
            envelope = json.loads(value)
            failure = ModelBoundaryFailureTerminal.model_validate(envelope["payload"])
        except (ValueError, KeyError, TypeError):
            return None
        if failure.correlation_id != request_id or failure.origin_topic != command:
            return None
        return dict(envelope)

    @staticmethod
    def _refused(
        request: ModelFloorFillQueueRowsRequest, error: str
    ) -> ModelFloorFillQueueRowsResult:
        return ModelFloorFillQueueRowsResult(request_id=request.request_id, error=error)

    def _answered(
        self, request: ModelFloorFillQueueRowsRequest
    ) -> ModelFloorFillQueueRowsResult:
        answer = self.handle(request)
        if answer.error:
            raise FloorFillUnreadableError(answer.error)
        return answer

    def load(self, key: str) -> ModelStateRead:
        answer = self._answered(
            ModelFloorFillQueueRowsRequest(request_id=uuid.uuid4(), read_keys=(key,))
        )
        for row in answer.rows:
            if row.key == key:
                return ModelStateRead(payload=row.payload, version=row.version)
        return ModelStateRead(payload=None, version=0)

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool:
        write = ModelQueueRowWrite(
            key=key,
            expected_version=expected_version,
            new_version=new_version,
            payload=payload,
        )
        answer = self._answered(
            ModelFloorFillQueueRowsRequest(request_id=uuid.uuid4(), write=write)
        )
        return answer.written == 1


__all__: list[str] = ["HandlerFloorFillQueueRowsSend"]
