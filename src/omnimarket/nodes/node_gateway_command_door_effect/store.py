# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The door's command store. Every read and write is keyed by the tenant the caller's token carried; there is no
lookup that takes a tenant from a request body, so one tenant can neither see nor complete another's command.

In memory on purpose for the first slice: a restart drops queued commands and the sender retries (the redelivery lease
already makes a runtime-side crash safe). A durable store is the next change.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections import deque

from omnimarket.nodes.node_gateway_command_door_effect.models.model_command_door import (
    ModelResultRequest,
    ModelSendRequest,
    ModelStoredCommand,
)


class StoreRefusedError(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class CommandStore:
    def __init__(
        self,
        *,
        lease_s: float,
        result_ttl_s: float,
        max_pending_per_runtime: int,
        max_stored_commands: int,
    ) -> None:
        self._lease_s = lease_s
        self._result_ttl_s = result_ttl_s
        self._max_pending = max_pending_per_runtime
        self._max_stored = max_stored_commands
        self._commands: dict[tuple[str, str], ModelStoredCommand] = {}
        self._queues: dict[tuple[str, str], deque[str]] = {}
        self._wake = asyncio.Condition()

    def _gc(self, now: float) -> None:
        for key, cmd in list(self._commands.items()):
            if (
                cmd.result is not None
                and cmd.delivered_at is not None
                and now - cmd.delivered_at > self._result_ttl_s
            ):
                del self._commands[key]

    async def enqueue(
        self, tenant_id: str, subject: str, request: ModelSendRequest
    ) -> ModelStoredCommand:
        now = time.monotonic()
        async with self._wake:
            self._gc(now)
            queue = self._queues.setdefault(
                (tenant_id, request.target_runtime_id), deque()
            )
            if len(queue) >= self._max_pending:
                raise StoreRefusedError(429, "runtime-queue-full")
            if len(self._commands) >= self._max_stored:
                raise StoreRefusedError(503, "store-full")
            command = ModelStoredCommand(
                command_id=str(uuid.uuid4()),
                tenant_id=tenant_id,
                target_runtime_id=request.target_runtime_id,
                kind=request.kind,
                payload=request.payload,
                correlation_id=request.correlation_id or str(uuid.uuid4()),
                origin_subject=subject,
                enqueued_at=now,
            )
            self._commands[(tenant_id, command.command_id)] = command
            queue.append(command.command_id)
            self._wake.notify_all()
            return command

    def _next_ready(
        self, tenant_id: str, runtime_id: str, now: float
    ) -> ModelStoredCommand | None:
        """One in-flight command per runtime: the head is redelivered only after its lease lapses."""
        queue = self._queues.get((tenant_id, runtime_id))
        while queue:
            command = self._commands.get((tenant_id, queue[0]))
            if command is None or command.result is not None:
                queue.popleft()
                continue
            if (
                command.delivered_at is not None
                and now - command.delivered_at < self._lease_s
            ):
                return None
            return command
        return None

    async def pull(
        self, tenant_id: str, runtime_id: str, wait_s: float
    ) -> ModelStoredCommand | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        async with self._wake:
            while True:
                now = time.monotonic()
                command = self._next_ready(tenant_id, runtime_id, now)
                if command is not None:
                    command.delivered_at = now
                    command.delivery_count += 1
                    return command.model_copy(deep=True)
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return None
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._wake.wait(), min(remaining, self._lease_s)
                    )

    async def complete(
        self, tenant_id: str, result: ModelResultRequest
    ) -> ModelStoredCommand:
        async with self._wake:
            command = self._commands.get((tenant_id, result.command_id))
            if command is None:
                raise StoreRefusedError(404, "unknown-command")
            if command.target_runtime_id != result.runtime_id:
                raise StoreRefusedError(403, "runtime-mismatch")
            if command.result is None:
                command.result = result
                command.delivered_at = time.monotonic()
            self._wake.notify_all()
            return command.model_copy(deep=True)

    async def read(self, tenant_id: str, command_id: str) -> ModelStoredCommand:
        async with self._wake:
            command = self._commands.get((tenant_id, command_id))
            if command is None:
                raise StoreRefusedError(404, "unknown-command")
            return command.model_copy(deep=True)


__all__ = ["CommandStore", "StoreRefusedError"]
