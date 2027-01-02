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
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any, Protocol, TypedDict, cast
from uuid import UUID, uuid5

from omnibase_infra.handlers.done_write_receipt_guard import (
    VERDICT_FILE_DIRNAME,
    DoneWriteReceiptGuard,
    DoneWriteRefusedError,
    is_done_state,
    process_state_dir,
    run_dod_verify_command,
)
from omnibase_infra.utils.util_dlq_credential_redaction import (
    CREDENTIAL_VALUE_PATTERNS,
)

from omnimarket.handlers.handler_lane_intake import LaneIntakeRefusedError
from omnimarket.handlers.node_timeouts_reader import load_node_timeouts
from omnimarket.handlers.process_environment import process_environment
from omnimarket.handlers.ticket_read_batch_bound import read_batch_concurrency
from omnimarket.inference.secret_store_resolver import SecretStoreConfigurationError
from omnimarket.models.model_guarded_done import EnumGuardedAnswer
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
    ModelTicketFirstText,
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
from omnimarket.occ_creation_revision import HISTORY_QUERY, ISSUE_QUERY
from omnimarket.occ_criterion_normalizer import rich_text_comparison_text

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
        EnumTicketOperation.READ_FIRST_TEXT,
    }
)


_TRACKER_TIME = re.compile(
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})"
)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_LIST_TYPES = {"bullet_list", "ordered_list", "todo_list", "task_list"}
_ALLOWED_ANCESTORS = {
    "doc",
    "blockquote",
    "bullet_list",
    "ordered_list",
    "todo_list",
    "task_list",
    "list_item",
}


def tracker_instant(raw: object) -> tuple[int, str] | None:
    """``(whole seconds, every fraction digit)`` of a time written with an offset."""
    if not isinstance(raw, str):
        return None
    match = _TRACKER_TIME.fullmatch(raw)
    if match is None:
        return None
    base, fraction, offset = match.group(1), match.group(2), match.group(3)
    if offset == "Z":
        offset = "+00:00"
    try:
        parsed = datetime.fromisoformat(base + offset)
    except ValueError:
        return None
    delta = parsed - _EPOCH
    seconds = delta.days * 86400 + delta.seconds
    frac = (fraction or "").rstrip("0")
    return (seconds, frac)


def _node_is_readable(node: object, ancestors: tuple[str, ...]) -> bool:
    if not isinstance(node, dict):
        return False
    node_type = node.get("type")
    if not isinstance(node_type, str) or not node_type:
        return False
    if node_type in _LIST_TYPES and any(a not in _ALLOWED_ANCESTORS for a in ancestors):
        return False
    if "content" in node:
        content = node["content"]
        if not isinstance(content, list):
            return False
        for child in content:
            if not _node_is_readable(child, (*ancestors, node_type)):
                return False
    if "attrs" in node and not isinstance(node["attrs"], dict):
        return False
    if node_type == "text" and not isinstance(node.get("text"), str):
        return False
    return True


def document_is_readable(content: object) -> bool:
    """Well formed, and no list sits where the projection would flatten it."""
    if not isinstance(content, dict):
        return False
    if content.get("type") != "doc":
        return False
    if not isinstance(content.get("content"), list):
        return False
    return _node_is_readable(content, ())


def first_revision(
    history: object, created_at: str
) -> tuple[str, str, dict[str, object] | None]:
    """``(reason, snapshot time, content)`` of the revision written at ``created_at``.

    Every revision is looked at. ``reason`` is empty when one is answered.
    """
    if not isinstance(history, list):
        return ("history_unread", "", None)
    creation = tracker_instant(created_at)
    unreadable = False
    matches: list[dict[str, object]] = []
    for entry in history:
        if not isinstance(entry, dict):
            unreadable = True
            continue
        instant = tracker_instant(entry.get("contentDataSnapshotAt"))
        if instant is None:
            unreadable = True
            continue
        if creation is not None and instant == creation:
            if not document_is_readable(entry.get("contentData")):
                unreadable = True
            matches.append(entry)
    if unreadable:
        return ("revision_unreadable", "", None)
    if not matches:
        return ("no_revision_at_creation", "", None)
    first_key = json.dumps(matches[0].get("contentData"), sort_keys=True)
    for entry in matches[1:]:
        if json.dumps(entry.get("contentData"), sort_keys=True) != first_key:
            return ("conflicting_revisions", "", None)
    first = matches[0]
    return (
        "",
        str(first["contentDataSnapshotAt"]),
        cast("dict[str, object]", first["contentData"]),
    )


class ProtocolTicketDocuments(Protocol):
    def document_query(self, query: str, variables: dict[str, object]) -> Any: ...


@dataclass
class _RateStop:
    """Set on the first rate-limit answer, in the thread that got it: no query follows."""

    hit: threading.Event = field(default_factory=threading.Event)
    retry_at: datetime | None = None


async def _first_text(
    source: ProtocolTicketDocuments,
    ticket_id: str,
    timeout_s: float,
    stop: _RateStop,
) -> ModelTicketFirstText:
    """One ticket's creation time and first text, or the one reason there is none."""
    created_at = ""

    def refused(reason: str) -> ModelTicketFirstText:
        return ModelTicketFirstText.model_validate(
            {
                "ticket_id": ticket_id,
                "created_at": created_at,
                "reason": reason,
                "retry_at": stop.retry_at if stop.hit.is_set() else None,
            }
        )

    def send(query: str, key: str) -> Any:
        if stop.hit.is_set():
            raise TicketRateLimitedError(stop.retry_at)
        try:
            return source.document_query(query, {"id": key})
        except TicketRateLimitedError as exc:
            stop.retry_at = exc.retry_at
            stop.hit.set()
            raise

    async def ask(query: str, key: str) -> Any:
        data = await asyncio.wait_for(asyncio.to_thread(send, query, key), timeout_s)
        return data["data"]

    stage = "ticket_unread"
    try:
        issue = (await ask(ISSUE_QUERY, ticket_id))["issue"]
        stated = issue["createdAt"]
        if issue["identifier"] != ticket_id or tracker_instant(stated) is None:
            return refused(stage)
        created_at = stated
        stage = "history_unread"
        document_id = issue["documentContent"]["id"]
        container = (await ask(HISTORY_QUERY, document_id))["documentContentHistory"]
        reason, snapshot_at, content = first_revision(container["history"], created_at)
        if reason or content is None:
            return refused(reason)
        return ModelTicketFirstText(
            ticket_id=ticket_id,
            created_at=created_at,
            snapshot_at=snapshot_at,
            comparison_text=rich_text_comparison_text(content),
        )
    except (SecretResolutionError, SecretStoreConfigurationError):
        raise
    except Exception as exc:
        # The type name alone: exception text can carry adapter headers.
        _LOG.warning("ticket first text: %s (%s)", stage, type(exc).__name__)
        return refused(stage)


async def _read_first_texts(
    source: ProtocolTicketDocuments, request: ModelCreateTicketRequest
) -> ModelCreateTicketResult:
    """Every requested ticket in request order, at most read_batch's bound at once."""
    contract = resources.files("omnimarket.nodes.node_create_ticket") / "contract.yaml"
    slots = asyncio.Semaphore(read_batch_concurrency(Path(str(contract))))
    stop = _RateStop()

    async def bounded(ticket_id: str) -> ModelTicketFirstText:
        async with slots:
            return await _first_text(source, ticket_id, request.read_timeout_s, stop)

    ids = dict.fromkeys(request.ticket_ids)
    return ModelCreateTicketResult(
        status="read_first_text",
        operation=EnumTicketOperation.READ_FIRST_TEXT,
        team=request.team,
        first_texts=list(await asyncio.gather(*(bounded(t) for t in ids))),
    )


def _done_write_guard() -> DoneWriteReceiptGuard:
    """The Done-write gate whose verifier checks run under this node's declared limit."""
    limit = load_node_timeouts("node_linear_ticket_write_effect").get(
        "done_write_check_timeout_seconds"
    )

    async def run(
        ticket_id: str, cwd: str, timeout: float
    ) -> tuple[dict[str, object] | None, int, str]:
        verdict, code, error = await run_dod_verify_command(
            ticket_id,
            cwd,
            timeout,
            env={**process_environment(), "DOD_VERIFY_CHECK_TIMEOUT_S": str(limit)},
        )
        if verdict is None and error.startswith("Timeout running dod_verify"):
            error = f"{error} after {timeout:g} s, no verdict read"
        return verdict, code, error

    return DoneWriteReceiptGuard(run_dod_verify=run)


def _handler(lane: str) -> HandlerCreateTicket:
    return HandlerCreateTicket(
        lane_id=lane,
        require_description_stamp=True,
        done_write_guard=_done_write_guard(),
    )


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


def _graphql_codes(exc: BaseException) -> list[str]:
    """The Linear GraphQL codes carried on ``exc`` or its chain, if any.

    Only the codes are read, never the error text, so they are safe to log and
    to name on a terminal. A refused draft create sits behind the gateway's own
    refusal and the lookup after it, hence the walk over cause and context.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        codes = getattr(current, "graphql_codes", None)
        if codes:
            return list(codes)
        current = current.__cause__ or current.__context__
    return []


def _log_linear_codes(codes: list[str]) -> None:
    """Log the codes alone; exception text can carry adapter headers."""
    _LOG.warning("linear ticket write: linear graphql codes %s", ",".join(codes))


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
            # A request with expected joins only one equal in its whole identity.
            compared = request if request.expected else request.ticket_request()
            asked = json.dumps(
                compared.model_dump(mode="json", exclude={"correlation_id"}),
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
            reason: str,
            codes: list[str] | None = None,
            cause: str | None = None,
            guarded: EnumGuardedAnswer = EnumGuardedAnswer.NOT_WRITTEN,
        ) -> ModelTicketWriteFailed:
            return ModelTicketWriteFailed(
                **identity,
                reason=reason,
                terminal_failure_cause=cause if cause is not None else reason,
                finding_codes=codes or [],
                guarded_answer=guarded if request.expected else None,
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
            # A guarded Done delivered again after it completed is judged again, never
            # answered from the record: the ticket may have been reopened since.
            if cacheable and key in self._done and request.expected is None:
                return cached.model_copy(
                    update={"correlation_id": request.correlation_id, "replayed": True}
                )
            started = datetime.now(UTC)
            try:
                core = self._factory(request.requested_by_lane)
                if request.operation is EnumTicketOperation.READ_FIRST_TEXT:
                    result = await _read_first_texts(
                        cast("ProtocolTicketDocuments", core), request.ticket_request()
                    )
                else:
                    result = await asyncio.to_thread(
                        core.handle, request.ticket_request()
                    )
            except TicketRateLimitedError as exc:
                _LOG.warning("linear ticket write: rate limited")
                return failed(
                    "rate_limited", ["exception:InfraRateLimitedError"]
                ).model_copy(update={"retry_at": exc.retry_at})
            except TicketDraftError as exc:
                codes = _graphql_codes(exc)
                if codes:
                    _log_linear_codes(codes)
                    return failed(exc.reason, [f"linear:{code}" for code in codes])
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
                # The gate's first line, so the log alone names the cause.
                line = next(iter(exc.decision.reason.splitlines()), "")
                for pattern in _REDACTED_VALUES:
                    line = pattern.sub("[REDACTED]", line)
                _LOG.warning(
                    "linear ticket write: done write refused ticket=%s "
                    "correlation_id=%s lane=%s cause=%s",
                    request.ticket_id,
                    request.correlation_id,
                    request.requested_by_lane,
                    line[:500],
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
                codes = _graphql_codes(exc)
                if codes:
                    _log_linear_codes(codes)
                # Exception text may contain HTTP headers or adapter credentials,
                # so the log and the terminal carry the type name alone.
                _LOG.warning(
                    "linear ticket write: operation failed (%s)", type(exc).__name__
                )
                return failed(
                    "linear_error" if request.draft is not None else "operation_failed",
                    [
                        f"exception:{type(exc).__name__}",
                        *[f"linear:{code}" for code in codes],
                    ],
                    guarded=EnumGuardedAnswer.UNRESOLVED,
                )
            if result.status == "refused":
                return failed(
                    result.refusal or "refused",
                    result.finding_codes,
                    guarded=result.guarded_answer or EnumGuardedAnswer.NOT_WRITTEN,
                )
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
