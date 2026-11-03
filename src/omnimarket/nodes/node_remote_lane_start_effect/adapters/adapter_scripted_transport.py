# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scripted lane-host transport: answers from a script and records every call in order.

It is the transport the golden scenarios, the parity legs and the unit tests run against; it
touches no host. ``calls`` may be shared with a scripted ledger so one list carries the order
of every effect a lane start performs.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, ClassVar

from omnibase_spi.contracts.services import (
    ModelLanePrepareWorktreeRequest,
    ModelLanePrepareWorktreeResult,
    ModelLaneReadEngineExitRequest,
    ModelLaneReadEngineExitResult,
    ModelLaneReadLogTailRequest,
    ModelLaneReadLogTailResult,
    ModelLaneStartEngineRequest,
    ModelLaneStartEngineResult,
    ModelLaneStopEngineRequest,
    ModelLaneStopEngineResult,
)


class ScriptedLaneHostTransport:
    """Implements ProtocolLaneHostTransport from a script."""

    synchronous_execution: ClassVar[bool] = True

    def __init__(
        self,
        *,
        prepare: ModelLanePrepareWorktreeResult | None = None,
        start: ModelLaneStartEngineResult | None = None,
        exits: Iterable[ModelLaneReadEngineExitResult] = (),
        stop: ModelLaneStopEngineResult | None = None,
        log_batches: Iterable[Iterable[str]] = (),
        calls: list[str] | None = None,
    ) -> None:
        self._prepare = prepare or ModelLanePrepareWorktreeResult(
            prepared=True,
            registry_root="/scripted/registry_root",
            workdir="/scripted/work",
        )
        self._start = start or ModelLaneStartEngineResult(
            state="started", session_id="scripted-session"
        )
        self._exits = list(exits) or [
            ModelLaneReadEngineExitResult(running=False, exit_code=0)
        ]
        self._stop = stop or ModelLaneStopEngineResult(confirmed=True, exit_code=143)
        self._log_batches = [tuple(batch) for batch in log_batches]
        self.calls: list[str] = calls if calls is not None else []
        self.requests: list[Any] = []
        self._exit_reads = 0
        self._log_reads = 0

    def _record(self, name: str, request: object) -> None:
        self.calls.append(f"host:{name}")
        self.requests.append(request)

    def prepare_worktree(
        self, request: ModelLanePrepareWorktreeRequest
    ) -> ModelLanePrepareWorktreeResult:
        self._record("prepare_worktree", request)
        return self._prepare

    def start_engine_detached(
        self, request: ModelLaneStartEngineRequest
    ) -> ModelLaneStartEngineResult:
        self._record("start_engine_detached", request)
        return self._start

    def read_engine_exit(
        self, request: ModelLaneReadEngineExitRequest
    ) -> ModelLaneReadEngineExitResult:
        self._record("read_engine_exit", request)
        index = min(self._exit_reads, len(self._exits) - 1)
        self._exit_reads += 1
        return self._exits[index]

    def stop_engine(
        self, request: ModelLaneStopEngineRequest
    ) -> ModelLaneStopEngineResult:
        self._record("stop_engine", request)
        return self._stop

    def read_log_tail(
        self, request: ModelLaneReadLogTailRequest
    ) -> ModelLaneReadLogTailResult:
        self._record("read_log_tail", request)
        batch = (
            self._log_batches[self._log_reads]
            if self._log_reads < len(self._log_batches)
            else ()
        )
        self._log_reads += 1
        return ModelLaneReadLogTailResult(
            lines=batch,
            next_offset=request.offset + sum(len(line) + 1 for line in batch),
        )
