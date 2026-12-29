# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two nodes of the loop over a bus and a table in memory, restartable (OMN-28423).

``rows`` is the table: it is all that survives :meth:`LoopBus.restart`, which re-imports the
handler and codec modules (their module state is lost, as with a new process) and builds new
instances. Each reducer call is wired as the runtime wires ``state_io``: the row is bound,
the handler runs, and the codec's staged row is written back.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)
from pydantic import BaseModel

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    ModelGenerationAnswered,
    ModelGenerationCallSent,
    ModelGenerationCheckDue,
    ModelGenerationOpenRunsFound,
    ModelGenerationPageDue,
    ModelGenerationReplyArrived,
    ModelGenerationRunAdmitted,
    ModelGenerationRunRequest,
    ModelGenerationStateReduced,
    ModelGenerationTick,
    ModelGenerationUnanswered,
    ModelTestRunCompleted,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_open_runs_overlay import (
    ModelFunctionGenerationOpenRunsOverlay,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)

_NODES = "omnimarket.nodes.node_function_generation"
#: The clock of a new bus: the time of the run command of the fixtures.
AT = datetime(2026, 12, 26, tzinfo=UTC)
_MODULES = (
    f"{_NODES}_reducer.handlers.handler_function_generation_reducer",
    f"{_NODES}_reducer.handlers.handler_function_generation_reducer",
    f"{_NODES}_orchestrator.handlers.handler_function_generation_orchestrator",
    f"{_NODES}_open_run_read_effect.handlers.handler_function_generation_open_run_read",
)


def limits() -> ModelFunctionGenerationOverlay:
    return ModelFunctionGenerationOverlay(
        max_tries_without_progress=3,
        max_unserved_calls=2,
        max_call_wait_seconds=60,
        max_test_wait_seconds=600,
    )


def tick(start: datetime, index: int) -> ModelGenerationTick:
    now = start + timedelta(seconds=61 * index)
    return ModelGenerationTick(
        now=now,
        tick_id=uuid4(),
        sequence_number=index,
        scheduled_at=now,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


class LoopBus:
    """``lose_writes`` names row keys whose next write fails; ``writes`` and ``reads`` count what was done.

    ``now`` is the clock of the orchestrator. A state event waits ``queue_seconds`` before it is sent,
    and ``sent_record`` holds, per call, the moment its command left the loop, read from no stored state.
    With ``hold_receipts`` the send receipts are kept in ``held`` and never reach the reducer by themselves.
    """

    def __init__(self, page_size: int = 50, start: datetime | None = None) -> None:
        self.rows: dict[str, str] = {}
        self.now = start or AT
        self.queue_seconds = 0
        self.sent_record: dict[UUID, datetime] = {}
        self.hold_receipts = False
        self.held: list[ModelGenerationCallSent] = []
        self.page_size = page_size
        self.lose_writes: list[str] = []
        self.writes: list[str] = []
        self.reads: list[int] = []
        self.restart()

    def restart(self) -> None:
        codec_module, reducer_module, orchestrator_module, reader_module = (
            importlib.reload(importlib.import_module(name)) for name in _MODULES
        )
        self._stored_key = reader_module.StoredRunKey
        self._reader = reader_module.HandlerFunctionGenerationOpenRunRead(
            settings=lambda: ModelFunctionGenerationOpenRunsOverlay(
                page_size=self.page_size,
                database_url_secret_ref="env:STAND_IN_DB_URL",
            ),
            reader=self._read_page,
        )
        self._codec = codec_module.StateIoCodec()
        self._reducer = reducer_module.HandlerFunctionGenerationReducer()
        self._orchestrator = orchestrator_module.HandlerFunctionGenerationOrchestrator(
            limits=limits, clock=lambda: self.now
        )

    def _reduce(self, message: Any) -> list[BaseModel]:
        key = message.job_key
        stored = self.rows.get(key)
        token = CONTEXTVAR_STATE_IO_ROWS.set({key: (stored, 0)})
        try:
            out = self._reducer.handle(message)
            written = self._codec.flush(key)
        finally:
            CONTEXTVAR_STATE_IO_ROWS.reset(token)
        if written is not None:
            if key in self.lose_writes:
                # The write failed: the runtime commits the offset and publishes nothing of it.
                self.lose_writes.remove(key)
                return []
            self.rows[key] = written
            self.writes.append(key)
        if out is None:
            return []
        return list(out) if isinstance(out, list) else [out]

    async def _read_page(
        self, secret_ref: str, after: str, limit: int
    ) -> Sequence[Any]:
        """The page query over the rows in memory: any state, in key order."""
        keys = sorted(k for k in self.rows if k > after)[:limit]
        self.reads.append(len(keys))
        page = []
        for key in keys:
            row = json.loads(self.rows[key])
            run = row.get("run") or {}
            page.append(self._stored_key(key, row["state"], run.get("run_id")))
        return page

    def deliver(self, message: BaseModel) -> list[BaseModel]:
        """Run one message through the nodes until only commands for others are left.

        Returns what left the loop: delegation requests, test commands and events.
        """
        left: list[BaseModel] = []
        queue: list[BaseModel] = [message]
        while queue:
            item = queue.pop(0)
            if isinstance(item, ModelGenerationRunRequest):
                queue.extend(self._orchestrator.handle(item))
            elif isinstance(item, ModelGenerationPageDue):
                queue.append(asyncio.run(self._reader.handle(item)))
            elif isinstance(item, ModelGenerationStateReduced):
                queue.extend(self._reduce(item))
                self.now += timedelta(seconds=self.queue_seconds)
                for sent in self._orchestrator.handle(item):
                    if isinstance(sent, ModelGenerationCallSent):
                        (self.held if self.hold_receipts else queue).append(sent)
                        continue
                    if isinstance(sent, ModelDelegationRequest | ModelTestRunRequest):
                        self.sent_record[sent.correlation_id] = self.now
                    left.append(sent)
            elif isinstance(
                item,
                ModelGenerationAnswered
                | ModelGenerationUnanswered
                | ModelTestRunCompleted,
            ):
                queue.extend(self._orchestrator.handle(item))
            else:
                if isinstance(
                    item,
                    ModelGenerationRunAdmitted
                    | ModelGenerationCallSent
                    | ModelGenerationReplyArrived
                    | ModelGenerationTick
                    | ModelGenerationCheckDue
                    | ModelGenerationOpenRunsFound,
                ):
                    if isinstance(item, ModelGenerationTick):
                        self.now = max(self.now, item.now)
                    queue.extend(self._reduce(item))
                elif not isinstance(item, ModelTestRunRequest):
                    raise AssertionError(f"no route for {type(item).__name__}")
        return left
