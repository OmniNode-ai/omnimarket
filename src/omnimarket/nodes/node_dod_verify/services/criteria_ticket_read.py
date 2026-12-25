# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Read a ticket's body for the durable gate and the criteria check (OMN-21146).

:class:`BusTicketReader` sends ``node_linear_ticket_write_effect``'s ``read`` operation over
the event bus, so the process running dod_verify holds no Linear credential. The bus lane
and the wait are declared in this node's ``contract.yaml``.

:class:`TrackerCriteriaReader` reads through a ``ProtocolProjectTracker`` (OMN-21676); only
the ``rebind-criteria`` CLI mode uses it.

A failure is a typed :class:`ModelTicketCriteriaRead` carrying a reason, never an empty body:
an unreadable ticket must refuse, where the OCC transcriber's reader may swallow an outage.
A reason names the failure class or the node's typed codes only, because an exception raised
by a client can carry the request it failed on, headers included.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from omnimarket.models.model_ticket_io import EnumTicketOperation
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.contract_topics import contract_section
from omnimarket.nodes.node_dod_verify.models.model_ticket_criteria_read import (
    ModelTicketCriteriaRead,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import clamp_to_budget

_REQUESTED_BY = "node_dod_verify"

__all__ = [
    "BusTicketReader",
    "ProtocolCriteriaIssue",
    "ProtocolCriteriaTracker",
    "TrackerCriteriaReader",
    "contract_ticket_reader",
    "read_ticket_through_tracker",
]


class ProtocolCriteriaIssue(Protocol):
    """The two fields of a tracker issue the criteria check reads."""

    @property
    def identifier(self) -> str: ...

    @property
    def description(self) -> str | None: ...


class ProtocolCriteriaTracker(Protocol):
    """The slice of ``ProtocolProjectTracker`` a ticket-body read uses."""

    async def get_issue(self, issue_id: str) -> ProtocolCriteriaIssue: ...

    async def close(self) -> None: ...


async def read_ticket_through_tracker(
    tracker: ProtocolCriteriaTracker, ticket_id: str
) -> ModelTicketCriteriaRead:
    """The ticket body from ``tracker``, or the reason it could not be read."""
    try:
        issue = await tracker.get_issue(ticket_id)
    except KeyError:
        return _unavailable(ticket_id, "the tracker holds no such ticket")
    except Exception as error:
        return _unavailable(
            ticket_id, f"the tracker read failed ({type(error).__name__})"
        )
    if issue.identifier != ticket_id:
        return _unavailable(ticket_id, "the tracker returned a different ticket")
    description = issue.description
    return ModelTicketCriteriaRead(
        ticket_id=ticket_id,
        description=description if isinstance(description, str) else "",
    )


def _unavailable(ticket_id: str, reason: str) -> ModelTicketCriteriaRead:
    return ModelTicketCriteriaRead(ticket_id=ticket_id, unavailable_reason=reason)


def _run_blocking(work: Awaitable[ModelTicketCriteriaRead]) -> ModelTicketCriteriaRead:
    """Run ``work`` to completion from sync code, on a worker thread when a loop is running."""

    async def _await() -> ModelTicketCriteriaRead:
        return await work

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_await())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _await()).result()


class TrackerCriteriaReader:
    """A ``ProtocolDodTicketCriteriaReader`` over a tracker built per read.

    The tracker comes from an async factory (the secret store resolves its credential), is used
    for one read and is closed, so no connection outlives the loop it was opened on. A factory
    that raises is a ticket that could not be read.
    """

    def __init__(
        self, tracker_factory: Callable[[], Awaitable[ProtocolCriteriaTracker]]
    ):
        self._tracker_factory = tracker_factory

    def read(self, ticket_id: str) -> ModelTicketCriteriaRead:
        """The ticket body, or the reason it could not be read."""
        return _run_blocking(self._read(ticket_id))

    async def _read(self, ticket_id: str) -> ModelTicketCriteriaRead:
        try:
            tracker = await self._tracker_factory()
        except Exception as error:
            return _unavailable(
                ticket_id, f"no ticket tracker could be built ({type(error).__name__})"
            )
        try:
            return await read_ticket_through_tracker(tracker, ticket_id)
        finally:
            with contextlib.suppress(Exception):  # a failed close changes no verdict
                await tracker.close()


class BusTicketReader:
    """A ``ProtocolDodTicketCriteriaReader`` over the ticket node's ``read`` operation."""

    def __init__(self, *, bus_lane: str, timeout_seconds: float) -> None:
        self._bus_lane = bus_lane
        self._timeout_seconds = timeout_seconds

    def read(self, ticket_id: str) -> ModelTicketCriteriaRead:
        """The ticket body, or the reason it could not be read. Never raises."""
        try:
            return self._read(ticket_id)
        except Exception as error:
            return _unavailable(
                ticket_id, f"the bus ticket read failed ({type(error).__name__})"
            )

    def _read(self, ticket_id: str) -> ModelTicketCriteriaRead:
        # The transport the scheduled closers and ``onex ticket`` use.
        from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
            bus_ticket_call,
        )

        call = bus_ticket_call(
            bus_lane=self._bus_lane,
            timeout_s=clamp_to_budget(self._timeout_seconds),
        )
        terminal = call(
            ModelTicketWriteRequest(
                operation=EnumTicketOperation.READ,
                ticket_id=ticket_id,
                correlation_id=uuid4(),
                idempotency_key=f"{ticket_id}:read",
                requested_by_lane=_REQUESTED_BY,
            )
        )
        body = terminal.payload
        if terminal.failed or body.get("outcome") != "completed":
            return _unavailable(
                ticket_id,
                f"the ticket node refused the read ({body.get('reason')} "
                f"{body.get('finding_codes')})",
            )
        result = body.get("result")
        if not isinstance(result, dict):
            return _unavailable(ticket_id, "the ticket node answered no result")
        if result.get("ticket_id") != ticket_id:
            return _unavailable(
                ticket_id, "the ticket node returned a different ticket"
            )
        description = result.get("description_body")
        if not isinstance(description, str):
            return _unavailable(ticket_id, "the ticket node answered no description")
        return ModelTicketCriteriaRead(ticket_id=ticket_id, description=description)


def contract_ticket_reader(contract_path: Path) -> BusTicketReader:
    """The bus reader with the lane and wait ``contract_path`` declares."""
    return BusTicketReader(
        bus_lane=str(contract_section(contract_path, "ticket_read", "bus_lane")),
        timeout_seconds=float(
            str(contract_section(contract_path, "ticket_read", "timeout_seconds"))
        ),
    )
