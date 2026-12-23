# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The deferred phase's two ports as deployed: lab work units and the bus append (OMN-27485)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from omnimarket.handlers.ledger_append_via_node import append_row_via_bus
from omnimarket.models.model_lab_work_unit import (
    MAX_TIMEOUT_SECONDS,
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models.model_session_recovery_deferred import (
    ModelSessionRecoveryDeferredRequest,
)
from omnimarket.nodes.node_session_recovery_orchestrator.protocols import (
    ProtocolDeferredLabWorkCaller,
)

#: A caller may name a different bus append command here; it is a command ending before ``append``.
LEDGER_COMMAND_ENV = "ONEX_SESSION_RECOVERY_LEDGER_COMMAND"
#: The pool host must have the agent CLI and a logged-in session for it.
AGENT_TOOLS = ("claude", "claude-login")
AGENT_LAUNCHER = (
    "src/omnimarket/nodes/node_llm_delegation_call_effect/handlers/"
    "handler_agent_session.py"
)
#: ModelLabWorkUnitRequest bounds each argv word; a longer brief is split.
_ARGV_WORD_CHARS = 20_000
#: Two advertisement cadences of the lab-work contract plus slack.
_ADVERTISEMENT_WINDOW_SECONDS = 22.0
_RESULT_INSTRUCTION = (
    "\n\nRESULT LINE: finish your reply with ONE line of compact JSON, "
    '{"items": ["..."]}, one string per item (no code fence, nothing after it).'
)


class BusRecoveryMessageSink:
    """One row to the ledger host over the lane's declared bus."""

    async def send(
        self, row: str, *, lane: str, request_id: UUID, timeout_seconds: float
    ) -> tuple[bool, str]:
        return await asyncio.to_thread(
            append_row_via_bus,
            row,
            lane=lane,
            request_id=request_id,
            command_env=LEDGER_COMMAND_ENV,
            timeout_s=max(1, int(timeout_seconds)),
        )


def _items(name: str, output_tail: str) -> tuple[str, ...]:
    for line in reversed(output_tail.splitlines()):
        if not line.strip().startswith("{"):
            continue
        try:
            items = json.loads(line).get("items")
        except ValueError:
            break
        if isinstance(items, list) and all(isinstance(i, str) for i in items):
            return tuple(items)
        break
    raise RuntimeError(f"{name}: the unit printed no items result line")


class LabWorkDeferredUnitRunner:
    """One deferred unit is one headless agent session on a pool host."""

    def __init__(self, caller: ProtocolDeferredLabWorkCaller | None = None) -> None:
        self._caller = caller

    async def run(
        self,
        name: str,
        brief: str,
        model: str,
        request: ModelSessionRecoveryDeferredRequest,
        timeout_seconds: float,
    ) -> tuple[str, ...]:
        if self._caller is not None:
            return await self._dispatch(
                self._caller, name, brief, model, request, timeout_seconds
            )
        from omnimarket.delegated_test_loop.lane_bus import open_lab_run_bus
        from omnimarket.handlers.bus_binding.select import positional_opener
        from omnimarket.lab_work.bus import LabWorkCaller

        root = Path(request.workspace_root) if request.workspace_root else None
        async with positional_opener(open_lab_run_bus)(
            "kafka", request.bus_lane, None, root
        ) as bus:
            caller = LabWorkCaller(bus)
            try:
                return await self._dispatch(
                    caller, name, brief, model, request, timeout_seconds
                )
            finally:
                await caller.stop()

    async def _dispatch(
        self,
        caller: ProtocolDeferredLabWorkCaller,
        name: str,
        brief: str,
        model: str,
        request: ModelSessionRecoveryDeferredRequest,
        timeout_seconds: float,
    ) -> tuple[str, ...]:
        await caller.start()
        await caller.collect(min(_ADVERTISEMENT_WINDOW_SECONDS, timeout_seconds / 4))
        placement = caller.place(
            need_tools=AGENT_TOOLS, only_host=request.only_host, repo=request.repo
        )
        if not placement.placed:
            raise RuntimeError(
                f"{name}: no pool host can take the unit: {placement.describe()}"
            )
        text = brief + _RESULT_INSTRUCTION
        unit_id = uuid5(
            NAMESPACE_URL, f"{request.session_lane}:{request.compaction_id}:{name}"
        )
        unit = ModelLabWorkUnitRequest(
            work_unit_id=f"rec-{unit_id.hex[:24]}",
            target_host=placement.host_name,
            repo=request.repo,
            commit_sha=request.commit_sha,
            argv=[
                "python3",
                AGENT_LAUNCHER,
                model,
                *(
                    text[i : i + _ARGV_WORD_CHARS]
                    for i in range(0, len(text), _ARGV_WORD_CHARS)
                ),
            ],
            timeout_seconds=max(1, min(MAX_TIMEOUT_SECONDS, int(timeout_seconds))),
            lane=request.session_lane,
            need_tools=list(AGENT_TOOLS),
        )
        receipt = await caller.dispatch(unit)
        if (
            receipt.status is not EnumLabWorkUnitStatus.COMPLETED
            or receipt.exit_code != 0
        ):
            raise RuntimeError(
                f"{name}: lab work unit ended {receipt.status.value} "
                f"exit={receipt.exit_code} log={receipt.host}:{receipt.log_path}"
            )
        return _items(name, receipt.output_tail)


__all__ = ["BusRecoveryMessageSink", "LabWorkDeferredUnitRunner"]
