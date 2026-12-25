# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Linear writes run behind this effect; callers receive typed terminals.

Like the SCM effect, replay records are bounded and in-process. A timeout is
an unknown outcome: read before retrying across a worker restart. Writes are
serialized so concurrent redeliveries cannot both pass the replay check. Reads
and searches change nothing and take no lock, so they answer while a write runs:
a Done write's verifier reads its own ticket through this handler (OMN-25856).

A transition sent again under the same correlation id is the same attempt: a
caller that saw no terminal re-sends it, and gets that attempt's own answer,
joined while it runs or replayed after, so the verifier does not run twice
(OMN-26927). A new correlation id is a new attempt.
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
# Operations that change nothing in Linear: no write lock and no replay record.
_READ_OPERATIONS = frozenset(
    {
        EnumTicketOperation.READ,
        EnumTicketOperation.READ_BATCH,
        EnumTicketOperation.LIST_OPEN,
        EnumTicketOperation.SEARCH,
    }
)


def _fingerprint(request: ModelTicketWriteRequest) -> str:
    """Correlation ids change on retry; the operation and lane/run identity do not."""
    return hashlib.sha256(
        json.dumps(
            request.model_dump(mode="json", exclude={"correlation_id"}),
            sort_keys=True,
        ).encode()
    ).hexdigest()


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
        self._attempts: OrderedDict[tuple[UUID, str], asyncio.Task[Result]] = (
            OrderedDict()
        )
        self._done: OrderedDict[
            tuple[str, str, str, str], tuple[str, ModelTicketWriteCompleted]
        ] = OrderedDict()

    async def handle(self, request: ModelTicketWriteRequest) -> Result:
        # Canceling an await cannot stop the synchronous gateway thread. Keep
        # its lock and replay update alive until it finishes, so a retry waits
        # for that write instead of starting another one alongside it.
        if request.operation is not EnumTicketOperation.TRANSITION or request.dry_run:
            return await asyncio.shield(self._start(request))
        attempt = (request.correlation_id, _fingerprint(request))
        task = self._attempts.get(attempt)
        if task is None:
            task = self._attempts[attempt] = self._start(request)
            while len(self._attempts) > _RECORD_LIMIT:
                self._attempts.popitem(last=False)
            return await asyncio.shield(task)
        result = await asyncio.shield(task)
        if isinstance(result, ModelTicketWriteCompleted):
            return result.model_copy(update={"replayed": True})
        return result

    def _start(self, request: ModelTicketWriteRequest) -> asyncio.Task[Result]:
        task = asyncio.create_task(self._execute(request))
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)
        return task

    async def _execute(self, request: ModelTicketWriteRequest) -> Result:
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

        fingerprint = _fingerprint(request)
        key = (
            request.team,
            request.requested_by_lane,
            request.operation.value,
            request.idempotency_key,
        )
        read_only = request.operation in _READ_OPERATIONS
        cacheable = not read_only and not request.dry_run and request.draft is None
        async with contextlib.nullcontext() if read_only else self._lock:
            if cacheable and key in self._done:
                previous, cached = self._done[key]
                if previous != fingerprint:
                    return failed("idempotency_conflict")
                return cached.model_copy(
                    update={"correlation_id": request.correlation_id, "replayed": True}
                )
            try:
                core = self._factory(request.requested_by_lane)
                result = await asyncio.to_thread(core.handle, request.ticket_request())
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
                    "linear_error" if request.draft is not None else "operation_failed",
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
