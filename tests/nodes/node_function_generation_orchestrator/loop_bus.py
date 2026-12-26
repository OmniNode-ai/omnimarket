# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two nodes of the loop over a bus and a table in memory, restartable (OMN-28423).

``rows`` is the table: it is all that survives :meth:`LoopBus.restart`, which re-imports the
handler and codec modules (their module state is lost, as with a new process) and builds new
instances. Each reducer call is wired as the runtime wires ``state_io``: the row is bound,
the handler runs, and the codec's staged row is written back.
"""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)
from pydantic import BaseModel

from omnimarket.models.function_generation import (
    ModelGenerationAnswered,
    ModelGenerationCheckDue,
    ModelGenerationRunAdmitted,
    ModelGenerationRunRequest,
    ModelGenerationStateReduced,
    ModelGenerationTick,
    ModelGenerationUnanswered,
    ModelTestRunCompleted,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)

_NODES = "omnimarket.nodes.node_function_generation"
_MODULES = (
    f"{_NODES}_reducer.state_codec",
    f"{_NODES}_reducer.handlers.handler_function_generation_reducer",
    f"{_NODES}_orchestrator.handlers.handler_function_generation_orchestrator",
)


def limits() -> ModelFunctionGenerationOverlay:
    return ModelFunctionGenerationOverlay(
        max_tries_without_progress=3,
        max_unserved_calls=2,
        max_call_wait_seconds=60,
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
    def __init__(self) -> None:
        self.rows: dict[str, str] = {}
        self.restart()

    def restart(self) -> None:
        codec_module, reducer_module, orchestrator_module = (
            importlib.reload(importlib.import_module(name)) for name in _MODULES
        )
        self._codec = codec_module.StateIoCodec()
        self._reducer = reducer_module.HandlerFunctionGenerationReducer()
        self._orchestrator = orchestrator_module.HandlerFunctionGenerationOrchestrator(
            limits=limits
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
            self.rows[key] = written
        if out is None:
            return []
        return list(out) if isinstance(out, list) else [out]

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
            elif isinstance(item, ModelGenerationStateReduced):
                queue.extend(self._reduce(item))
                for sent in self._orchestrator.handle(item):
                    left.append(sent)
            else:
                if isinstance(
                    item,
                    ModelGenerationRunAdmitted
                    | ModelGenerationAnswered
                    | ModelGenerationUnanswered
                    | ModelGenerationTick
                    | ModelGenerationCheckDue
                    | ModelTestRunCompleted,
                ):
                    queue.extend(self._reduce(item))
                elif not isinstance(item, ModelTestRunRequest):
                    raise AssertionError(f"no route for {type(item).__name__}")
        return left
