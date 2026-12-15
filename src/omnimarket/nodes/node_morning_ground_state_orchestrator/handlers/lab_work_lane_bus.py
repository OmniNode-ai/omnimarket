# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane bus the morning lab work units travel on, and the receipt's result line (OMN-18954).

The node runs on the local runtime's in-memory bus, which has no ``subscribe_ungrouped``;
the run's ``labWork.bus_lane`` names the declared lane whose broker bus carries the units.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any, cast

from ..models.model_morning_ground_state import (
    ModelMorningGroundStateRequest,
    ModelMorningLabWorkTarget,
)
from ..protocols.protocol_morning_lab_work import ProtocolMorningLabWorkCaller


class MorningPhaseLabWorkError(RuntimeError):
    """A phase could not run as lab work, or ran and returned no usable result."""


def open_declared_lane_bus(
    lane: str, workspace_root: str | None = None
) -> AbstractAsyncContextManager[Any]:
    """The same open ``onex lab-work run --bus-lane <lane>`` does."""
    from omnimarket.delegated_test_loop.lane_bus import open_lab_run_bus
    from omnimarket.handlers.bus_binding.select import positional_opener

    return positional_opener(open_lab_run_bus)(
        "kafka", lane, None, Path(workspace_root) if workspace_root else None
    )


def lab_work_caller(bus: Any) -> ProtocolMorningLabWorkCaller:
    from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
    from omnimarket.lab_work.bus import LabWorkCaller

    return LabWorkCaller(cast(ProtocolLabRunBus, bus))


def result_line(output_tail: str) -> str | None:
    """The last JSON line of a receipt's output tail, or None."""
    for line in reversed(output_tail.splitlines()):
        line = line.strip()
        if not (line.startswith("{") or line == "null"):
            continue
        try:
            json.loads(line)
        except ValueError:
            continue
        return line
    return None


class LabWorkLaneBus:
    """Mixin: opens the run's lane bus once, refuses an unusable bus, closes at the end."""

    _event_bus: Any
    _caller: ProtocolMorningLabWorkCaller | None
    _started: bool
    _caller_lock: asyncio.Lock

    def _init_lane_bus(
        self,
        bus_opener: Callable[..., AbstractAsyncContextManager[Any]] | None,
        caller_factory: Callable[[Any], ProtocolMorningLabWorkCaller] | None,
    ) -> None:
        self._bus_opener = bus_opener or open_declared_lane_bus
        self._caller_factory = caller_factory or lab_work_caller
        self._opened = contextlib.AsyncExitStack()
        self._bus_opened = False

    def refuse_unusable_bus(self, run: ModelMorningGroundStateRequest) -> None:
        """Refuse by name, before any phase, a run whose bus cannot carry the lab work units.

        The run's runtime bus is in memory when the node runs on the local runtime, and an
        in-memory bus has no ``subscribe_ungrouped``: the lab-work caller read its first
        advertisement window through it and failed there, at the first phase that needed it.
        The run's ``labWork.bus_lane`` names the declared lane the units travel on instead.
        """
        if self._caller is not None or run.lab_work is None:
            return
        self._refuse_runtime_bus(run.lab_work)

    def _refuse_runtime_bus(self, target: ModelMorningLabWorkTarget) -> None:
        if target.bus_lane is not None or self._event_bus is None:
            return
        if hasattr(self._event_bus, "subscribe_ungrouped"):
            return
        raise MorningPhaseLabWorkError(
            f"the run's event bus is {type(self._event_bus).__name__}, which has no "
            "subscribe_ungrouped, and the run names no labWork.bus_lane: the lab work "
            "units need a broker bus (name the declared lane, for example dev); "
            "refusing before any phase"
        )

    async def aclose(self) -> None:
        """Close the lane bus this handler opened, if it opened one."""
        async with self._caller_lock:
            await self._opened.aclose()
            self._opened = contextlib.AsyncExitStack()
            if self._bus_opened:
                self._caller = None
                self._started = False
                self._bus_opened = False

    async def _ready_caller(
        self, target: ModelMorningLabWorkTarget
    ) -> ProtocolMorningLabWorkCaller:
        async with self._caller_lock:
            if self._caller is None:
                if target.bus_lane is not None:
                    bus = await self._opened.enter_async_context(
                        self._bus_opener(target.bus_lane, target.workspace_root)
                    )
                    self._bus_opened = True
                elif self._event_bus is None:
                    raise ValueError(
                        "morning ground-state requires the runtime event_bus"
                    )
                else:
                    self._refuse_runtime_bus(target)
                    bus = self._event_bus
                self._caller = self._caller_factory(bus)
            if not self._started:
                await self._caller.start()
                self._started = True
            return self._caller
