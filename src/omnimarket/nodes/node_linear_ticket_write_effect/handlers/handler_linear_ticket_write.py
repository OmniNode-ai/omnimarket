# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Linear writes run behind this effect; callers receive typed terminals.

Like the SCM effect, replay records are bounded and in-process. A timeout is
an unknown outcome: read before retrying across a worker restart. Reads and
searches change nothing and take no lock, so they answer while a write runs:
a Done write's verifier reads its own ticket through this handler (OMN-25856).

A Done write runs that verifier inside its call, so it takes no write lock: Done
writes queue behind each other only, one verifier run at a time, and every other
write takes the write lock (OMN-26927). Writes naming the same ticket or the
same replay key run in arrival order, so concurrent redeliveries cannot both pass
the replay check. A Done write identical to one waiting or running on its ticket
takes that run's answer, unless a later write other than a comment has arrived.

The contract's ``consume_concurrency`` lets the consumer hand over a command while
another runs (OMN-27938). A write waits for the reads that arrived before it. It
can finish ahead of an earlier Done write to another ticket: the consumer commits
no further than its oldest unfinished record, so if the process dies during that
Done write, the later write is delivered again after its replay record is gone.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import re
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, TypedDict
from uuid import UUID, uuid5

from omnibase_infra.handlers.done_write_receipt_guard import (
    VERDICT_FILE_DIRNAME,
    DoneWriteRefusedError,
    is_done_state,
    process_state_dir,
)
from omnibase_infra.utils.util_dlq_credential_redaction import (
    CREDENTIAL_VALUE_PATTERNS,
)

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
# The most of a failing check's output a refusal adds to the gate's reason.
_OUTPUT_TAIL_CHARS = 2000
# The shared value patterns name no GitHub token, and a gh check can print one.
_REDACTED_VALUES = (
    *CREDENTIAL_VALUE_PATTERNS,
    re.compile(r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}"),
)
_LOG = logging.getLogger(__name__)
# Operations that change nothing in Linear: no write lock and no replay record.
_READ_OPERATIONS = frozenset(
    {
        EnumTicketOperation.READ,
        EnumTicketOperation.READ_BATCH,
        EnumTicketOperation.LIST_OPEN,
        EnumTicketOperation.SEARCH,
        EnumTicketOperation.LIST_COMMENTS,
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


def _failing_check_tail(ticket_id: str, since: datetime) -> str:
    """The first failing item of the verdict the gate wrote for this write.

    The gate's reason is cut short, and the verdict file it writes sits in this
    process's state directory, which a caller cannot read (OMN-25856). Returns
    ``""`` when no verdict file of this ticket was written since ``since``.
    """
    state_dir = process_state_dir()
    if not state_dir:
        return ""
    first = f"{ticket_id}-{since.strftime('%Y%m%dT%H%M%S%fZ')}.json"
    written = sorted(
        path
        for path in (Path(state_dir) / VERDICT_FILE_DIRNAME).glob(f"{ticket_id}-*.json")
        if path.name >= first
    )
    if not written:
        return ""
    try:
        items = json.loads(written[-1].read_text(encoding="utf-8"))["failing_items"]
        item = min(items, key=lambda entry: entry["status"] != "failed")
        head = f"{item['evidence_id']} {item['status']}, output tail:"
        output = str(item["output_tail"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _LOG.warning(
            "linear ticket write: verdict file unread (%s)", type(exc).__name__
        )
        return ""
    for pattern in _REDACTED_VALUES:
        output = pattern.sub("[REDACTED]", output)
    return f"{head}\n{output[-_OUTPUT_TAIL_CHARS:]}"


def _refusal_cause(reason: str, tail: str) -> str:
    """``reason`` then ``tail``, within the limit; the tail keeps its end."""
    room = _CAUSE_LIMIT - len(reason[:_CAUSE_LIMIT]) - 1
    if not tail or room <= 0:
        return reason[:_CAUSE_LIMIT]
    if len(tail) > room:
        head, _, output = tail.partition("\n")
        keep = room - len(head) - 1
        tail = f"{head}\n{output[-keep:]}" if keep > 0 else tail[-room:]
    return f"{reason[:_CAUSE_LIMIT]}\n{tail}"


def _replay_key(request: ModelTicketWriteRequest) -> tuple[str, str, str, str]:
    return (
        request.team,
        request.requested_by_lane,
        request.operation.value,
        request.idempotency_key,
    )


def _joined(first: Result, request: ModelTicketWriteRequest) -> Result:
    """The answer of the Done write ``request`` joined, under its own identity."""
    assert not isinstance(first, tuple)  # only a draft create answers two events
    update: dict[str, object] = {
        "correlation_id": request.correlation_id,
        "idempotency_key": request.idempotency_key,
        "requested_by_lane": request.requested_by_lane,
        "requested_by_run": request.requested_by_run,
    }
    if isinstance(first, ModelTicketWriteCompleted):
        update["replayed"] = True
    return first.model_copy(update=update)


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
        # The newest unfinished write of each ticket, replay key and verifier run.
        self._newest: dict[tuple[str, ...], asyncio.Task[Result]] = {}
        # Per ticket: the unfinished Done write a repeat of it may join.
        self._joinable: dict[str, tuple[str, asyncio.Task[Result]]] = {}
        self._inflight: set[asyncio.Task[Result]] = set()
        self._reading: set[asyncio.Task[Result]] = set()
        self._done: OrderedDict[
            tuple[str, str, str, str], tuple[str, ModelTicketWriteCompleted]
        ] = OrderedDict()

    async def handle(self, request: ModelTicketWriteRequest) -> Result:
        # Canceling an await cannot stop the synchronous gateway thread. Keep
        # its lock and replay update alive until it finishes, so a retry waits
        # for that write instead of starting another one alongside it.
        if request.operation in _READ_OPERATIONS:
            task = self._start(request, frozenset())
            self._reading.add(task)
            task.add_done_callback(self._reading.discard)
            return await asyncio.shield(task)

        ticket = (request.ticket_id or "").strip().upper()
        done = (
            request.operation is EnumTicketOperation.TRANSITION
            and not request.dry_run
            and is_done_state(name=request.state)
        )
        asked = ""
        if done:
            asked = json.dumps(
                request.ticket_request().model_dump(
                    mode="json", exclude={"correlation_id"}
                ),
                sort_keys=True,
            )
            running = self._joinable.get(ticket)
            if running is not None and running[0] == asked:
                return _joined(await asyncio.shield(running[1]), request)

        order: list[tuple[str, ...]] = [("ticket", ticket)] if ticket else []
        if not request.dry_run and request.draft is None:
            order.append(("key", *_replay_key(request)))
        if done:
            order.append(("verifier",))
        earlier = self._reading.union(
            self._newest[entry] for entry in order if entry in self._newest
        )
        task = self._start(request, frozenset(earlier), done=done)
        for entry in order:
            self._newest[entry] = task
        if done:
            self._joinable[ticket] = (asked, task)
        elif request.operation is not EnumTicketOperation.COMMENT:
            # It may change what the next Done write is judged on.
            self._joinable.pop(ticket, None)
        task.add_done_callback(functools.partial(self._forget, ticket, order))
        return await asyncio.shield(task)

    def _start(
        self,
        request: ModelTicketWriteRequest,
        earlier: frozenset[asyncio.Task[Result]],
        *,
        done: bool = False,
    ) -> asyncio.Task[Result]:
        task = asyncio.create_task(self._execute(request, earlier, done=done))
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)
        return task

    def _forget(
        self,
        ticket: str,
        order: list[tuple[str, ...]],
        task: asyncio.Task[Result],
    ) -> None:
        for entry in order:
            if self._newest.get(entry) is task:
                del self._newest[entry]
        running = self._joinable.get(ticket)
        if running is not None and running[1] is task:
            del self._joinable[ticket]

    async def _execute(
        self,
        request: ModelTicketWriteRequest,
        earlier: frozenset[asyncio.Task[Result]],
        *,
        done: bool,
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
        key = _replay_key(request)
        read_only = request.operation in _READ_OPERATIONS
        cacheable = not read_only and not request.dry_run and request.draft is None
        # Waited for before the lock, so a write held for its ticket holds no other.
        # A Done write's own read arrives later and is not waited for.
        if earlier:
            await asyncio.wait(earlier)
        # A Done write's turn is its place in the verifier queue, waited for above.
        unlocked = read_only or done
        async with contextlib.nullcontext() if unlocked else self._lock:
            if cacheable and key in self._done:
                previous, cached = self._done[key]
                if previous != fingerprint:
                    return failed("idempotency_conflict")
                return cached.model_copy(
                    update={"correlation_id": request.correlation_id, "replayed": True}
                )
            started = datetime.now(UTC)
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
                    cause=_refusal_cause(
                        exc.decision.reason,
                        _failing_check_tail(request.ticket_id or "", started),
                    ),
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
