# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Seams of node_superseded_run_sweep_effect (OMN-27690)."""

from __future__ import annotations

from collections.abc import Coroutine
from typing import Any, Protocol, runtime_checkable

from omnimarket.nodes.node_superseded_run_sweep_effect.models import ModelSweepRun


@runtime_checkable
class ProtocolSweepStateStore(Protocol):
    """Sweep state behind a port, never a file on one host."""

    async def read(self, key: str) -> dict[str, Any] | None: ...

    async def write(self, key: str, value: dict[str, Any]) -> None: ...

    async def delete(self, key: str) -> None: ...


@runtime_checkable
class ProtocolSweepRunner(Protocol):
    """Starts node_superseded_run_cancel_effect for one repository within a timeout."""

    async def run(
        self, repo: str, timeout_s: float, *, dry_run: bool = False
    ) -> ModelSweepRun: ...


@runtime_checkable
class ProtocolSweepProcesses(Protocol):
    """Starts a sweep that outlives the tick and reads whether it still lives."""

    def start(self, sweep: Coroutine[Any, Any, Any]) -> int: ...

    def alive(self, sweep_id: int) -> bool: ...

    async def drain(self) -> None: ...


@runtime_checkable
class ProtocolSweepToken(Protocol):
    """The GitHub token the cancel node reads, or "" when no source holds it."""

    async def token(self) -> str: ...


@runtime_checkable
class ProtocolSweepClock(Protocol):
    """Monotonic seconds, for the sweep's budget."""

    def monotonic(self) -> float: ...
