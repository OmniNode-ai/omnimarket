# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Default adapters of the sweep's seams, used when the container registers none.

Sweep state lives in process memory, the sweep is a task on the runtime's event
loop, and the token is the cancel node's GITHUB_TOKEN secret.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Coroutine
from itertools import count
from typing import Any
from uuid import uuid4

from omnimarket.inference.secret_store_resolver import resolve_api_key_async
from omnimarket.models.superseded_run.model_superseded_run_sweep import (
    ModelSupersededRunSweepRequest,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.container.container_sweep import (
    cancel_superseded_runs,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.models import ModelSweepRun


class InMemorySweepStateStore:
    """Sweep state for the life of the process; a restart starts a fresh memo."""

    def __init__(self) -> None:
        self._rows: dict[str, dict[str, Any]] = {}

    async def read(self, key: str) -> dict[str, Any] | None:
        return self._rows.get(key)

    async def write(self, key: str, value: dict[str, Any]) -> None:
        self._rows[key] = value

    async def delete(self, key: str) -> None:
        self._rows.pop(key, None)


class InProcessSweeps:
    """Starts a sweep as a task of the running loop and reads whether it lives."""

    def __init__(self) -> None:
        self._ids = count(1)
        self._tasks: dict[int, asyncio.Task[Any]] = {}

    def start(self, sweep: Coroutine[Any, Any, Any]) -> int:
        sweep_id = next(self._ids)
        self._tasks = {k: t for k, t in self._tasks.items() if not t.done()}
        self._tasks[sweep_id] = asyncio.create_task(sweep)
        return sweep_id

    def alive(self, sweep_id: int) -> bool:
        task = self._tasks.get(sweep_id)
        return task is not None and not task.done()

    async def drain(self) -> None:
        await asyncio.gather(*self._tasks.values())


class ContractSecretToken:
    """Resolves GITHUB_TOKEN, the secret the cancel node's contract declares."""

    async def token(self) -> str:
        secret = await resolve_api_key_async(
            "GITHUB_TOKEN", required=False, env_var_fallback="GITHUB_TOKEN"
        )
        return "" if secret is None else secret.get_secret_value()


class CancelNodeStarter:
    """Runs the cancel node's handler for one repository within a timeout."""

    async def run(
        self, repo: str, timeout_s: float, *, dry_run: bool = False
    ) -> ModelSweepRun:
        start = time.monotonic()
        request = ModelSupersededRunSweepRequest(
            correlation_id=uuid4(), repo=repo, dry_run=dry_run
        )
        try:
            result = await asyncio.wait_for(cancel_superseded_runs(request), timeout_s)
        except Exception as exc:
            return ModelSweepRun(
                failure=f"{type(exc).__name__}: {exc}"[:240],
                timed_out=isinstance(exc, TimeoutError),
                elapsed_s=_since(start),
            )
        return ModelSweepRun(result=result, elapsed_s=_since(start))


def _since(start: float) -> float:
    return round(time.monotonic() - start, 2)
