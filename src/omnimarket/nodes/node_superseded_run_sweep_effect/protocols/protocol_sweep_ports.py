# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Seams of node_superseded_run_sweep_effect (OMN-27690): state, runner, liveness, token."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from omnimarket.nodes.node_superseded_run_sweep_effect.models import ModelSweepRun


@runtime_checkable
class ProtocolSweepStateStore(Protocol):
    """Sweep state in the settings store or the database, never a file on one host."""

    async def read(self, key: str) -> dict[str, Any] | None: ...

    async def write(self, key: str, value: dict[str, Any]) -> None: ...

    async def delete(self, key: str) -> None: ...


@runtime_checkable
class ProtocolSweepRunner(Protocol):
    """Starts node_superseded_run_cancel_effect for one repository within a timeout."""

    async def run(self, repo: str, timeout_s: float) -> ModelSweepRun: ...
