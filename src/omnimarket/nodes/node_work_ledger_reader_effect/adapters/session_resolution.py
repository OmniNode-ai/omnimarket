# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep a stalled OS resolver out of the ledger reader's runner shutdown.

Cancelling getaddrinfo does not stop the system call. Share one pending
daemon worker per lookup across sessions, without caching DNS answers.
The last reader can leave while the OS is still resolving the name.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Awaitable, Callable
from contextlib import suppress
from threading import Lock, Thread
from typing import Any

_lock = Lock()
_pending: dict[tuple[Any, ...], set[asyncio.Future[list[Any]]]] = {}


def _deliver(waiter: asyncio.Future[list[Any]], answer: list[Any] | Exception) -> None:
    if waiter.done():
        return
    if isinstance(answer, Exception):
        waiter.set_exception(answer)
    else:
        waiter.set_result(answer)


def _resolve(key: tuple[Any, ...]) -> None:
    answer: list[Any] | Exception
    try:
        answer = socket.getaddrinfo(*key)
    except Exception as exc:
        answer = exc
    with _lock:
        waiters = tuple(_pending.pop(key))
    for waiter in waiters:
        # A cancelled reader can close its loop after the snapshot.
        with suppress(RuntimeError):
            waiter.get_loop().call_soon_threadsafe(_deliver, waiter, answer)


async def lookup(
    host: str,
    port: str | int,
    *,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
) -> list[Any]:
    key = (host, port, family, type, proto, flags)
    waiter: asyncio.Future[list[Any]] = asyncio.get_running_loop().create_future()
    with _lock:
        if key not in _pending:
            Thread(target=_resolve, args=(key,), name="ledger-dns", daemon=True).start()
            _pending[key] = set()
        waiters = _pending[key]
        waiters.add(waiter)
    try:
        return await waiter
    finally:
        # Detach even if the shared system lookup never returns.
        with _lock:
            waiters.discard(waiter)


async def startup_resolver(
    host: str, bootstrap_port: str, deadline: float
) -> Callable[..., Awaitable[list[Any]]]:
    """Hand the TCP bootstrap answer to the first matching connection only."""
    answer = await lookup(host, bootstrap_port, type=socket.SOCK_STREAM)

    async def resolve(name: str, port: str | int, **options: int) -> list[Any]:
        nonlocal answer
        if (
            answer
            and name == host
            and str(port) == bootstrap_port
            and options.get("type") == socket.SOCK_STREAM
            and not any(options.get(k) for k in ("family", "proto", "flags"))
            and asyncio.get_running_loop().time() < deadline
        ):
            result, answer = answer, []
            return result
        return await lookup(name, port, **options)

    return resolve
