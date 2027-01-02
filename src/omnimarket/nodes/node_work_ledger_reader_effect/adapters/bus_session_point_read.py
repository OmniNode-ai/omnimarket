# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus session read port: every page of a window inside one reusable connection (OMN-23977).

``CommandPointRead`` spawns one ``onex ledger query --stdin`` process per page; each page paid
the process start and the Kafka connect again (measured on the dev bus 2026-11-12: about 3.7 s
and 5 s against 0.3 to 1.7 s of node time). The infra query client holds one connection open
across queries when it is entered as an async context manager; this port enters it once, on the
first read, and answers every page of the window from it. The handler closes the port after one
read (``ProtocolClosable``), so a session never outlives the read that opened it.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    _now,
    _request,
    answer_from_json,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.session_resolution import (
    lookup,
    startup_resolver,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    ModelPointAnswer,
    ModelPointQuery,
)


class ProtocolBusQueryClient(Protocol):
    """The infra query client: an async context manager whose ``query`` is one request."""

    async def __aenter__(self) -> ProtocolBusQueryClient: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

    async def query(
        self, request: dict[str, Any], *, timeout_s: float
    ) -> dict[str, Any]: ...


@contextlib.asynccontextmanager
async def open_reader_session(
    config: ModelKafkaEventBusConfig,
    declared_in: Path,
    lane: str,
    page_seconds: int,
    *,
    client_factory: Callable[[ModelKafkaEventBusConfig], ProtocolBusQueryClient],
) -> AsyncIterator[ProtocolBusQueryClient]:
    """Select a resolvable address before Infra's lazy query client can publish.

    Infra starts the transport inside query(). A query error could come after
    publication, so never switch addresses or replay a request on that error.
    """
    from omnimarket.handlers.bus_connect.open_kafka import (
        advertised_names_dialled_at,
        declared_addresses,
    )
    from omnimarket.handlers.bus_connect.policy import (
        load_broker_fallbacks,
        load_connect_policy,
    )

    loop = asyncio.get_running_loop()
    deadline = loop.time() + page_seconds
    policy = load_connect_policy(declared_in, lane)
    fallbacks = load_broker_fallbacks(
        declared_in, lane, policy.default_broker_fallbacks
    )
    # Kafka handles multi-broker bootstraps itself. Never treat a list as one DNS name.
    addresses = declared_addresses(
        config.bootstrap_servers, () if "," in config.bootstrap_servers else fallbacks
    )
    address, names = addresses[-1]
    resolver: Callable[..., Awaitable[list[Any]]] = lookup
    for index, (candidate, aliases) in enumerate(addresses[:-1]):
        host, _, port = candidate.rpartition(":")
        # Leave a share of the same page budget for every remaining address.
        share = (deadline - loop.time()) / (len(addresses) - index)
        try:
            async with asyncio.timeout(min(share, policy.connect_deadline_seconds)):
                resolver = await startup_resolver(host.strip("[]"), port, deadline)
        except (socket.gaierror, TimeoutError):
            continue
        address, names = candidate, aliases
        break
    with advertised_names_dialled_at(names, address, resolver=resolver):
        selected = config.model_copy(update={"bootstrap_servers": address})
        async with client_factory(selected) as session:
            yield session


class BusSessionPointRead:
    """Reads each page through one open session; an error is an answer, never a raise."""

    def __init__(
        self,
        client_factory: Callable[
            [], contextlib.AbstractAsyncContextManager[ProtocolBusQueryClient]
        ],
        timeout_seconds: int,
        new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
        *,
        stamp_deadline: bool = False,
        clock: Callable[[], datetime] = _now,
        sender: str | None = None,
    ) -> None:
        self._sender = sender
        self._client_factory = client_factory
        self._timeout = timeout_seconds
        self._new_id = new_id
        self._stamp_deadline = stamp_deadline
        self._clock = clock
        self._runner: asyncio.Runner | None = None
        self._stack: contextlib.AsyncExitStack | None = None
        self._client: ProtocolBusQueryClient | None = None
        #: How many sessions this port has opened; a window read opens exactly one.
        self.sessions_opened = 0

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        correlation_id = self._new_id()
        deadline = (
            self._clock() + timedelta(seconds=self._timeout)
            if self._stamp_deadline
            else None
        )
        request = _request(
            query, correlation_id, deadline=deadline, sender=self._sender
        )
        try:
            if self._runner is None:
                self._runner = asyncio.Runner()
            answer = self._runner.run(self._query(request))
        except asyncio.CancelledError:
            self.close()
            raise
        except (
            Exception
        ) as exc:  # boundary: a failed page is an error answer, never a raise
            self.close()
            return ModelPointAnswer(
                error=f"bus-session-failed:{type(exc).__name__}:{str(exc)[:160]}"
            )
        return answer_from_json(answer, correlation_id)

    @property
    def sender(self) -> str | None:
        """The name each request carries for the member's counting line (OMN-27953)."""
        return self._sender

    @property
    def stamps_deadline(self) -> bool:
        """Whether each request carries the deadline this port will wait to (OMN-26609)."""
        return self._stamp_deadline

    async def _query(self, request: dict[str, Any]) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        end = loop.time() + self._timeout
        async with asyncio.timeout_at(end):
            if self._client is None:
                self._stack = contextlib.AsyncExitStack()
                self._client = await self._stack.enter_async_context(
                    self._client_factory()
                )
                self.sessions_opened += 1
            remaining = end - loop.time()
            if remaining <= 0:
                raise TimeoutError("ledger reader startup exhausted its page budget")
            return await self._client.query(request, timeout_s=remaining)

    def close(self) -> None:
        """Close the session; safe to call twice and when never opened; never raises."""
        runner, stack = self._runner, self._stack
        self._runner = self._stack = self._client = None
        with contextlib.suppress(Exception):
            if runner is not None and stack is not None:
                runner.run(stack.aclose())
        with contextlib.suppress(Exception):
            if runner is not None:
                runner.close()


__all__ = ["BusSessionPointRead", "ProtocolBusQueryClient"]
