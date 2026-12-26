# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Linear writes run behind this effect; callers receive typed terminals.

Like the SCM effect, replay records are bounded and in-process. A timeout is
an unknown outcome: read before retrying across a worker restart. Writes are
serialized so concurrent redeliveries cannot both pass the replay check. Reads
and searches change nothing and take no lock, so they answer while a write runs:
a Done write's verifier reads its own ticket through this handler (OMN-25856).

The contract's ``consume_concurrency`` lets the consumer hand over a read while a
write runs (OMN-27938). A write still waits for the reads that arrived before it,
so no write finishes ahead of an unfinished earlier record: the consumer commits
no further than its oldest one, and a write past it would run again after the
process died, when its replay record is gone.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
from collections import OrderedDict
from collections.abc import Callable
from typing import Protocol, TypedDict
from uuid import UUID, uuid5

from omnibase_infra.handlers.done_write_receipt_guard import DoneWriteRefusedError

from omnimarket.handlers.handler_lane_intake import LaneIntakeRefusedError
from omnimarket.inference.secret_store_resolver import SecretStoreConfigurationError
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.secret_store.model_secret_resolution_error import (
    SecretResolutionError,
)
from omnimarket.models.ticket_rate_limit import TicketRateLimitedError
from omnimarket.models.ticket_write_io import (
    ModelTicketContractWritten,
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
    log_token,
)
from omnimarket.nodes.node_create_ticket import (
    HandlerCreateTicket,
    TicketDraftError,
    TicketGuardRefusedError,
    TicketGuardUnavailableError,
)

Result = (
    ModelTicketWriteCompleted
    | ModelTicketWriteFailed
    | tuple[ModelTicketContractWritten, ModelTicketWriteCompleted]
)
_RECORD_LIMIT = 1024
# A Done-write refusal carries the verifier's own stderr (the guard keeps up to
# 4000 characters of it after a ~70 character prefix). 300 characters cut a
# traceback before its exception line (OMN-25667).
_CAUSE_LIMIT = 4500
_LOG = logging.getLogger(__name__)


def _shared_copy_text(
    request: ModelTicketWriteRequest, result: ModelCreateTicketResult | None
) -> str:
    """``yes``, ``no`` or ``k/n`` for a read; ``n/a`` for an operation no copy can answer."""
    if request.operation is EnumTicketOperation.READ:
        return "yes" if result is not None and result.copy_answered else "no"
    if request.operation is EnumTicketOperation.READ_BATCH:
        answered = result.copy_answered if result is not None else None
        return f"{answered or 0}/{len(set(request.ticket_ids))}"
    return "n/a"


def _log_request(
    request: ModelTicketWriteRequest, result: ModelCreateTicketResult | None
) -> None:
    """One line per request: who asked, for what, and whether a kept copy answered (OMN-27938)."""
    tickets = request.ticket_ids or [
        request.ticket_id or (result.ticket_id if result is not None else "")
    ]
    _LOG.info(
        "ticket request: asker=%s run=%s operation=%s ticket=%s shared_copy=%s correlation_id=%s",
        request.requested_by_lane,
        log_token(request.requested_by_run),
        request.operation.value,
        ",".join(log_token(ticket) for ticket in tickets),
        _shared_copy_text(request, result),
        request.correlation_id,
    )


# Operations that change nothing in Linear: no write lock and no replay record.
_READ_OPERATIONS = frozenset(
    {
        EnumTicketOperation.READ,
        EnumTicketOperation.READ_BATCH,
        EnumTicketOperation.LIST_OPEN,
        EnumTicketOperation.SEARCH,
    }
)


def _handler(lane: str) -> HandlerCreateTicket:
    return HandlerCreateTicket(lane_id=lane, require_description_stamp=True)


def publish_written_event(
    draft_id: UUID, result: ModelCreateTicketResult
) -> ModelTicketContractWritten:
    if (
        result.contract is None
        or result.fingerprint is None
        or result.updated_at is None
    ):
        raise RuntimeError("draft completed without a checked Linear readback")
    content = json.dumps(
        [result.title, result.description_body],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(content).hexdigest()
    return ModelTicketContractWritten(
        event_id=uuid5(
            draft_id,
            f"ticket-contract-written:{result.ticket_id}:{result.fingerprint}:{digest}",
        ),
        draft_id=draft_id,
        ticket_id=result.ticket_id,
        fingerprint=result.fingerprint,
        content_sha256=digest,
        updated_at=result.updated_at,
    )


class _Identity(TypedDict):
    correlation_id: UUID
    operation: EnumTicketOperation
    idempotency_key: str
    requested_by_lane: str
    requested_by_run: str | None


class ProtocolTicketHandler(Protocol):
    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult: ...


class HandlerLinearTicketWriteEffect:
    """Run the existing guard, adapter and create gateway with explicit lane identity."""

    def __init__(
        self, *, handler_factory: Callable[[str], ProtocolTicketHandler] = _handler
    ) -> None:
        self._factory = handler_factory
        self._lock = asyncio.Lock()
        self._inflight: set[asyncio.Task[Result]] = set()
        self._reading: set[asyncio.Task[Result]] = set()
        self._done: OrderedDict[
            tuple[str, str, str, str], tuple[str, ModelTicketWriteCompleted]
        ] = OrderedDict()

    async def handle(self, request: ModelTicketWriteRequest) -> Result:
        # Canceling an await cannot stop the synchronous gateway thread. Keep
        # its lock and replay update alive until it finishes, so a retry waits
        # for that write instead of starting another one alongside it.
        earlier_reads = frozenset(self._reading)
        task = asyncio.create_task(self._execute(request, earlier_reads))
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)
        if request.operation in _READ_OPERATIONS:
            self._reading.add(task)
            task.add_done_callback(self._reading.discard)
        return await asyncio.shield(task)

    async def _execute(
        self,
        request: ModelTicketWriteRequest,
        earlier_reads: frozenset[asyncio.Task[Result]],
    ) -> Result:
        identity: _Identity = {
            "correlation_id": request.correlation_id,
            "operation": request.operation,
            "idempotency_key": request.idempotency_key,
            "requested_by_lane": request.requested_by_lane,
            "requested_by_run": request.requested_by_run,
        }

        def failed(
            reason: str, codes: list[str] | None = None, cause: str | None = None
        ) -> ModelTicketWriteFailed:
            return ModelTicketWriteFailed(
                **identity,
                reason=reason,
                terminal_failure_cause=cause if cause is not None else reason,
                finding_codes=codes or [],
            )

        # Correlation ids change on retry; the operation and lane/run identity do not.
        fingerprint = hashlib.sha256(
            json.dumps(
                request.model_dump(mode="json", exclude={"correlation_id"}),
                sort_keys=True,
            ).encode()
        ).hexdigest()
        key = (
            request.team,
            request.requested_by_lane,
            request.operation.value,
            request.idempotency_key,
        )
        answered: ModelCreateTicketResult | None = None
        read_only = request.operation in _READ_OPERATIONS
        cacheable = not read_only and not request.dry_run and request.draft is None
        try:
            async with contextlib.nullcontext() if read_only else self._lock:
                # Inside the lock, so writes keep their arrival order. A Done write's
                # own read arrives later and is not waited for.
                if not read_only and earlier_reads:
                    await asyncio.wait(earlier_reads)
                if cacheable and key in self._done:
                    previous, cached = self._done[key]
                    if previous != fingerprint:
                        return failed("idempotency_conflict")
                    return cached.model_copy(
                        update={
                            "correlation_id": request.correlation_id,
                            "replayed": True,
                        }
                    )
                try:
                    core = self._factory(request.requested_by_lane)
                    result = await asyncio.to_thread(
                        core.handle, request.ticket_request()
                    )
                    answered = result
                except TicketRateLimitedError as exc:
                    _LOG.warning("linear ticket write: rate limited")
                    return failed(
                        "rate_limited", ["exception:InfraRateLimitedError"]
                    ).model_copy(update={"retry_at": exc.retry_at})
                except TicketDraftError as exc:
                    return failed(exc.reason)
                except TicketGuardRefusedError as exc:
                    return failed("guard_refused", exc.finding_codes)
                except (TicketGuardUnavailableError, LaneIntakeRefusedError):
                    return failed("guard_unavailable")
                except (SecretResolutionError, SecretStoreConfigurationError):
                    # The consumer cannot resolve the Linear key: say so, with the
                    # exception type only (its text is never put on a terminal).
                    _LOG.warning("linear ticket write: Linear key unresolved")
                    return failed("secret_unavailable", ["linear_api_key_unresolved"])
                except DoneWriteRefusedError as exc:
                    _LOG.warning(
                        "linear ticket write: done write refused (%s)",
                        type(exc).__name__,
                    )
                    return failed(
                        "done_write_refused",
                        ["done_write_gate_refused"],
                        cause=exc.decision.reason[:_CAUSE_LIMIT],
                    )
                except Exception as exc:
                    # Exception text may contain HTTP headers or adapter credentials,
                    # so the log and the terminal carry the type name alone.
                    _LOG.warning(
                        "linear ticket write: operation failed (%s)", type(exc).__name__
                    )
                    return failed(
                        "linear_error"
                        if request.draft is not None
                        else "operation_failed",
                        [f"exception:{type(exc).__name__}"],
                    )
                if result.status == "refused":
                    return failed(result.refusal or "refused", result.finding_codes)
                if result.status == "error":
                    return failed("invalid_request", result.finding_codes)
                completed = ModelTicketWriteCompleted(**identity, result=result)
                if request.draft_id is not None and not request.dry_run:
                    # The contract-routed dispatch awaits each publish in order.
                    return publish_written_event(request.draft_id, result), completed
                if cacheable:
                    self._done[key] = (fingerprint, completed)
                    while len(self._done) > _RECORD_LIMIT:
                        self._done.popitem(last=False)
                return completed
        finally:
            _log_request(request, answered)
