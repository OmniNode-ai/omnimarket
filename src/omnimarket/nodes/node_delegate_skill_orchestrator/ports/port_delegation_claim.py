# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Durable, command-keyed claim on a delegate-skill command (OMN-18887).

Why this exists
---------------
The consume path runs broker-side auto-commit and never calls ``commit()``, so
the fetch position advances ahead of in-flight handlers and delivery is
at-least-once by contract. Since OMN-18852 four records run in flight at once.
A rebalance, a crash or a rewind therefore re-runs a delegation end to end: a
fresh inference is issued, the provider is called again, and a second billing
row is written.

Nothing noticed. ``descriptor.idempotent`` is ``false`` and the handler went
straight to dispatch with no lookup of any kind. It is also the first way this
system can double-bill without anything failing -- every prior cost surprise
was a failed rung retried by the escalation ladder, visible in ``attempts`` on
the terminal, whereas a redelivery produces a second, independent,
apparently-clean success.

Why a CLAIM and not a lookup
----------------------------
A ``SELECT`` followed by a dispatch has a window, and with four records in
flight in one process two deliveries of the same record really can both pass
it. The claim is therefore a single statement whose RETURN VALUE is the "did I
win" answer.

The primitive is the one the adapter contract already has:
``upsert_returning`` with ``insert_only_columns``. An UPSERT on its own cannot
say who won, because it always writes. Marking ``claimed_at`` insert-only
changes that: on a conflict the column is NOT overwritten, so the value that
comes back is the FIRST claimer's. Comparing it against the value this call
passed settles the race with no read-then-act window, in one round trip, on
either backend the resolver can return.

Why not the existing idempotency store
--------------------------------------
``omnibase_infra``'s ``idempotency_records`` is real, durable and purpose-built,
and it does not apply here for three independent reasons: the auto-wired
boundary this node uses is explicitly built without idempotency concerns, no
deployment supplies the config section that constructs the store, and its
suppression branch returns WITHOUT publishing a terminal -- which would convert
this double-bill into the missing-envelope defect OMN-15504 exists to prevent.
It is also keyed on envelope id rather than correlation id.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast, runtime_checkable
from uuid import UUID, uuid4

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_hand_back import (
    ModelDelegationHandBack,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_late_answer import (
    ModelDelegationLateAnswer,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_reap_context import (
    ModelDelegationReapContext,
)
from omnimarket.projection.protocol_database import (
    ProtocolProjectionAttestedWrite,
    ProtocolProjectionDatabaseSync,
)

if TYPE_CHECKING:  # pragma: no cover - import-time only
    pass

CLAIMS_TABLE = "delegate_skill_command_claims"
REAP_CONTEXT_PREFIX = "reap:"
TERMINAL_SLOT_PREFIX = "slot:"
LATE_EVIDENCE_PREFIX = "late:"
# OMN-28148: "back:<delivery>:<n>" is the n-th time a stopping runtime handed the
# run back; "taken:<delivery>:<n>" is the one delivery that took that one up.
HAND_BACK_PREFIX = "back:"
TAKE_BACK_PREFIX = "taken:"
# Rows that are not a command's own claim.
_SIDE_ROW_PREFIXES = (
    REAP_CONTEXT_PREFIX,
    TERMINAL_SLOT_PREFIX,
    LATE_EVIDENCE_PREFIX,
    HAND_BACK_PREFIX,
    TAKE_BACK_PREFIX,
)

# OMN-18887: the key is the DELIVERY, not the correlation.
#
# Correlation is the RETRY identity by construction. It defaults to a fresh
# uuid4 but a caller may supply one, and callers do reuse them -- this repo's
# own suite drives a forced failure and a success under a single correlation.
# Keyed on it, a reused correlation would be answered with the first run's
# stale terminal and never dispatched, which is a worse defect than the
# double-bill this port exists to prevent.
#
# The delivering record's identity separates the two cleanly. A REDELIVERY is
# the same record arriving twice and carries the same identity; a NEW command
# reusing a correlation is a different record and carries a different one. So
# a retry after a real failure still runs, which is the property the two
# halves have to preserve to compose with OMN-18916 on the grading side.
_DELIVERY_COLUMN = "delivery_id"
_CLAIMED_AT_COLUMN = "claimed_at"


@dataclass(frozen=True)
class ModelDelegationClaimOutcome:
    """The answer to "may I run this command?".

    ``won`` is the whole verdict. ``served_terminal`` is populated only on a
    loss and only once the original run has recorded one, which is why it is
    optional even when the claim was lost: a redelivery can arrive while the
    first attempt is still in flight, and the honest answer then is "somebody
    else owns this and has not finished". ``content_conflict`` marks a loss
    where this delivery id first arrived with different content (OMN-27774).
    """

    won: bool
    served_terminal: dict[str, object] | None = None
    content_conflict: bool = False


def _stored_input_identity(raw: object) -> str | None:
    """The input digest of a stored reap context, ``None`` when it names none."""
    try:
        context = ModelDelegationReapContext.model_validate_json(str(raw))
    except ValueError:
        return None
    if context.request is None:
        return None
    return request_input_identity(context.request)


@dataclass(frozen=True)
class ModelDelegationTerminalOutcome:
    """Slot verdict; a losing attempt must publish nothing."""

    won: bool
    held: dict[str, object] | None


@dataclass(frozen=True)
class ModelStalledDelegationClaim:
    """An overdue, unhanded command with a first-claim context."""

    delivery_id: UUID
    claimed_at: datetime
    context: ModelDelegationReapContext
    hand_backs: int = 0


@dataclass(frozen=True)
class ModelDelegationReapOutcome:
    """The held terminal to hand off, whether newly written or healed."""

    won: bool
    terminal: dict[str, object]


# OMN-27774: what makes two commands the same operation on the same input. The
# correlation, the trace, the session and the delivery clock say who asked and when, never
# what was asked; the timeout and wait choose how long to wait for the answer.
_IDENTITY_EXCLUDED_FIELDS = frozenset(
    {
        "correlation_id",
        "trace_id",
        "span_id",
        "published_at",
        "session_id",
        "requested_timeout_seconds",
        "wait",
    }
)


def request_input_identity(request: ModelDelegateSkillRequest) -> str:
    """Digest of a command's operation and input, independent of its correlation.

    OMN-27774: a correlation is the retry identity and callers reuse it, so it
    cannot say whether a later command asks for the same thing as an earlier
    one. A true replay carries the same digest; a different command on a reused
    correlation does not.
    """
    canonical = json.dumps(
        request.model_dump(mode="json", exclude=set(_IDENTITY_EXCLUDED_FIELDS)),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@runtime_checkable
class ProtocolDelegationCorrelationGuardPort(Protocol):
    """Find a command that holds the same correlation with a different input."""

    def conflicting_delivery(
        self, *, delivery_id: UUID, correlation_id: UUID, input_identity: str
    ) -> UUID | None: ...


@runtime_checkable
class ProtocolDelegationIdempotencyPort(Protocol):
    """Claim a command and arbitrate its one terminal."""

    def claim(
        self,
        *,
        delivery_id: UUID,
        correlation_id: UUID,
        reap_context: ModelDelegationReapContext | None = None,
    ) -> ModelDelegationClaimOutcome: ...

    def record_terminal(
        self, *, delivery_id: UUID, terminal: dict[str, object]
    ) -> ModelDelegationTerminalOutcome: ...


@runtime_checkable
class ProtocolDelegationHandBackPort(Protocol):
    """Hand a run a stop interrupts to the next runtime, once per stop."""

    survives_process: bool
    """Whether a claim written here can be read after this process is gone."""

    def hand_back(
        self,
        *,
        delivery_id: UUID,
        correlation_id: UUID,
        record: ModelDelegationHandBack,
    ) -> None: ...

    def hand_backs(self, *, delivery_id: UUID, correlation_id: UUID) -> int: ...

    def take_back(
        self, *, delivery_id: UUID, correlation_id: UUID
    ) -> ModelDelegationHandBack | None: ...


class ProtocolDelegationReaperPort(Protocol):
    """Find overdue commands and hand off their slot winners."""

    def stalled_claims(
        self, *, now: datetime, limit: int
    ) -> list[ModelStalledDelegationClaim]: ...

    def reap(
        self, *, delivery_id: UUID, terminal: dict[str, object]
    ) -> ModelDelegationReapOutcome: ...


class ProtocolDelegationRecoveryPort(Protocol):
    """Join a late inner result to its durable outer command and terminal slot."""

    def pending_claims(
        self, *, correlation_id: UUID
    ) -> list[ModelStalledDelegationClaim]: ...

    def record_terminal(
        self, *, delivery_id: UUID, terminal: dict[str, object]
    ) -> ModelDelegationTerminalOutcome: ...

    def closed_run(
        self, *, correlation_id: UUID
    ) -> tuple[UUID, dict[str, object]] | None: ...

    def keep_late_answer(self, answer: ModelDelegationLateAnswer) -> None: ...


class _ProtocolClaimDatabase(
    ProtocolProjectionDatabaseSync, ProtocolProjectionAttestedWrite, Protocol
):
    """The claim store needs both attested writes and read-side queries."""


def _decode_terminal(raw: object) -> dict[str, object] | None:
    try:
        decoded = json.loads(str(raw))
    except (TypeError, ValueError):
        return None
    return decoded if isinstance(decoded, dict) else None


# OMN-28298: one store call, or one check-then-claim pair, at a time in this
# process. The event loop serialised them while they ran on it; off the loop
# this lock does, so two commands on one correlation cannot both pass the check.
_STORE_LOCK = threading.Lock()


def _call_under_store_lock[T](call: Callable[[], T]) -> T:
    with _STORE_LOCK:
        return call()


async def claim_store_call[T](call: Callable[[], T]) -> tuple[T, bool]:
    """Run a blocking claim-store call off the event loop (OMN-28298).

    A write that has started cannot be stopped, so a cancellation that arrives
    meanwhile is held until the store answers, as it was while the call ran on
    the loop. The flag says one arrived: a caller with more work to do cancels
    its task again, and a caller about to answer returns its answer.
    """

    pending = asyncio.ensure_future(asyncio.to_thread(_call_under_store_lock, call))
    cancelled = False
    while not pending.done():
        try:
            await asyncio.wait({pending})
        except asyncio.CancelledError:
            cancelled = True
            task = asyncio.current_task()
            if task is not None:
                task.uncancel()
    return pending.result(), cancelled


def _require_attested_write(
    database: ProtocolProjectionDatabaseSync,
) -> _ProtocolClaimDatabase:
    # The claim needs `upsert_returning`, which lives on the NARROWER
    # attested-write protocol rather than on the sync protocol every
    # adapter implements. That separation is deliberate upstream, and the
    # documented contract for a caller that needs it is to probe and
    # refuse LOUDLY naming the adapter, rather than to assume. A claim
    # that silently could not be made would let the double-bill straight
    # through, which is the one outcome this port exists to prevent.
    if not isinstance(database, ProtocolProjectionAttestedWrite):
        raise TypeError(
            f"{type(database).__name__} does not implement "
            "ProtocolProjectionAttestedWrite, so a delegate-skill command "
            "claim cannot be made atomically and a redelivery would "
            "re-run and re-bill the inference (OMN-18887)"
        )
    return cast(_ProtocolClaimDatabase, database)


class DelegationClaimPort:
    """``ProtocolDelegationIdempotencyPort`` over the sync projection adapter.

    Backend-agnostic on purpose: the same code path serves the local SQLite
    evidence target and the Postgres substrate the projection binding overlay
    selects, so AC4's durability does not depend on which one is configured.
    """

    def __init__(
        self,
        database: ProtocolProjectionDatabaseSync | None = None,
        *,
        resolve_database: Callable[[], ProtocolProjectionDatabaseSync] | None = None,
        survives_process: bool = False,
    ) -> None:
        # OMN-19654: `resolve_database` defers choosing the backing store to
        # the first claim. A claim is only ever attempted for a bus delivery,
        # so the bus-less CLI -- which builds this port through the same
        # handler and never claims -- does not need a runtime state root to
        # exist, while a runtime that does claim is still refused, loudly, at
        # the claim, when it declares none. Exactly one of the two is given.
        if (database is None) == (resolve_database is None):
            raise TypeError(
                "DelegationClaimPort takes exactly one of `database` or "
                "`resolve_database`"
            )
        self._resolve_database = resolve_database
        # OMN-28148: only a store another process reads can take a hand-back; a
        # file inside the runtime's own container is gone with it.
        self.survives_process = survives_process
        self._resolved: _ProtocolClaimDatabase | None = (
            _require_attested_write(database) if database is not None else None
        )
        # Four records run in flight in one process (OMN-18852), so the first
        # claims on a fresh port can race. The deferred store is resolved
        # under this lock so exactly one adapter is built and every caller
        # claims through it.
        self._resolve_lock = threading.Lock()
        # Claims written before the reaper existed have no reap row and never
        # will; each is probed once per process instead of once per tick.
        self._without_context: set[str] = set()

    def _database(self) -> _ProtocolClaimDatabase:
        resolved = self._resolved
        if resolved is not None:
            return resolved
        with self._resolve_lock:
            if self._resolved is None:
                if self._resolve_database is None:
                    raise RuntimeError(
                        "DelegationClaimPort has neither a database nor a "
                        "resolver (OMN-19654)"
                    )
                self._resolved = _require_attested_write(self._resolve_database())
            return self._resolved

    def _insert_only(
        self,
        key: str,
        correlation_id: str,
        raw: str,
        mine: str,
    ) -> list[dict[str, object]]:
        # correlation_id keeps the conflict arm writable, so RETURNING still
        # reports the first writer when both arbiter columns are insert-only.
        return self._database().upsert_returning(
            CLAIMS_TABLE,
            _DELIVERY_COLUMN,
            {
                _DELIVERY_COLUMN: key,
                "correlation_id": correlation_id,
                _CLAIMED_AT_COLUMN: mine,
                "terminal_json": raw,
            },
            insert_only_columns=frozenset({_CLAIMED_AT_COLUMN, "terminal_json"}),
            returning=(_CLAIMED_AT_COLUMN, "terminal_json"),
        )

    def claim(
        self,
        *,
        delivery_id: UUID,
        correlation_id: UUID,
        reap_context: ModelDelegationReapContext | None = None,
    ) -> ModelDelegationClaimOutcome:
        mine = datetime.now(UTC).isoformat()
        if reap_context is not None:
            offered = reap_context.model_dump_json()
            stored = self._insert_only(
                f"{REAP_CONTEXT_PREFIX}{delivery_id}",
                str(correlation_id),
                offered,
                mine,
            )
            # OMN-27774: the row keeps the FIRST delivery's request, so the
            # returned value says whether this delivery asks for the same thing.
            first = _stored_input_identity(
                stored[0].get("terminal_json") if stored else None
            )
            second = _stored_input_identity(offered)
            if first is not None and second is not None and first != second:
                return ModelDelegationClaimOutcome(won=False, content_conflict=True)
        # OMN-27775: the verdict token is per attempt, not a bare instant. Two
        # in-flight deliveries that read the same clock tick would otherwise
        # both see their own value come back and both dispatch.
        token = f"{mine}#{uuid4().hex}"
        rows = self._insert_only(str(delivery_id), str(correlation_id), "", token)
        if not rows:
            return ModelDelegationClaimOutcome(won=False)
        row = rows[0]
        if str(row.get(_CLAIMED_AT_COLUMN, "")) == token:
            return ModelDelegationClaimOutcome(won=True)
        raw = row.get("terminal_json")
        if not raw:
            slots = self._database().query(
                CLAIMS_TABLE, {_DELIVERY_COLUMN: f"{TERMINAL_SLOT_PREFIX}{delivery_id}"}
            )
            raw = slots[0].get("terminal_json") if slots else None
        return ModelDelegationClaimOutcome(
            won=False, served_terminal=_decode_terminal(raw)
        )

    def _slot(
        self, delivery_id: UUID, terminal: dict[str, object]
    ) -> ModelDelegationTerminalOutcome:
        # A per-attempt token, not a bare instant: two attempts that read the
        # same clock tick would otherwise both see their own value come back
        # and both believe they won the one terminal slot.
        mine = f"{datetime.now(UTC).isoformat()}#{uuid4().hex}"
        data = terminal.get("data")
        correlation_id = (
            str(data.get("correlation_id", "")) if isinstance(data, dict) else ""
        )
        rows = self._insert_only(
            f"{TERMINAL_SLOT_PREFIX}{delivery_id}",
            correlation_id,
            json.dumps(terminal, default=str),
            mine,
        )
        if not rows:
            raise RuntimeError("Terminal slot write returned no arbitration verdict")
        row = rows[0]
        won = str(row.get(_CLAIMED_AT_COLUMN, "")) == mine
        return ModelDelegationTerminalOutcome(
            won=won,
            held=None if won else _decode_terminal(row.get("terminal_json")) or {},
        )

    def _copy_terminal(self, delivery_id: UUID, terminal: dict[str, object]) -> None:
        # The INSERT arm needs claimed_at even on a conflict; insert-only keeps
        # the real claim instant fixed while the handoff marker is healed.
        self._database().upsert_returning(
            CLAIMS_TABLE,
            _DELIVERY_COLUMN,
            {
                _DELIVERY_COLUMN: str(delivery_id),
                _CLAIMED_AT_COLUMN: datetime.now(UTC).isoformat(),
                "terminal_json": json.dumps(terminal, default=str),
            },
            insert_only_columns=frozenset({_CLAIMED_AT_COLUMN}),
        )

    def record_terminal(
        self, *, delivery_id: UUID, terminal: dict[str, object]
    ) -> ModelDelegationTerminalOutcome:
        try:
            outcome = self._slot(delivery_id, terminal)
        except RuntimeError:
            # An unacknowledged write is not a slot win: another terminal may
            # already be held. Keep this attempt as evidence without publishing;
            # the reaper will heal a committed slot or close an empty one.
            outcome = ModelDelegationTerminalOutcome(won=False, held=None)
        if outcome.won:
            self._copy_terminal(delivery_id, terminal)
        else:
            data = terminal.get("data")
            status = str(data.get("status", "")) if isinstance(data, dict) else ""
            correlation_id = (
                str(data.get("correlation_id", "")) if isinstance(data, dict) else ""
            )
            self._insert_only(
                f"{LATE_EVIDENCE_PREFIX}{delivery_id}:{status}:{uuid4().hex}",
                correlation_id,
                json.dumps(terminal, default=str),
                datetime.now(UTC).isoformat(),
            )
        return outcome

    def conflicting_delivery(
        self, *, delivery_id: UUID, correlation_id: UUID, input_identity: str
    ) -> UUID | None:
        """The first other delivery on this correlation whose input differs.

        OMN-27774: finished commands count as well as pending ones, because a
        delayed completion of either can still arrive on the shared
        correlation. A claim with no stored request cannot name its input and
        is left alone.
        """
        for row in self._database().query(
            CLAIMS_TABLE, {"correlation_id": str(correlation_id)}
        ):
            key = str(row.get(_DELIVERY_COLUMN, ""))
            if key.startswith(_SIDE_ROW_PREFIXES):
                continue
            try:
                other = UUID(key)
            except ValueError:
                continue
            if other == delivery_id:
                continue
            contexts = self._database().query(
                CLAIMS_TABLE, {_DELIVERY_COLUMN: f"{REAP_CONTEXT_PREFIX}{other}"}
            )
            if not contexts:
                continue
            try:
                context = ModelDelegationReapContext.model_validate_json(
                    str(contexts[0].get("terminal_json", ""))
                )
            except ValueError:
                continue
            if (
                context.request is not None
                and request_input_identity(context.request) != input_identity
            ):
                return other
        return None

    def _side_rows(
        self, correlation_id: str, prefix: str
    ) -> dict[int, dict[str, object]]:
        """The rows of one command under ``prefix``, by their ordinal."""
        found: dict[int, dict[str, object]] = {}
        for row in self._database().query(
            CLAIMS_TABLE, {"correlation_id": correlation_id}
        ):
            key = str(row.get(_DELIVERY_COLUMN, ""))
            if not key.startswith(prefix):
                continue
            ordinal = key.removeprefix(prefix)
            if ordinal.isdigit():
                found[int(ordinal)] = row
        return found

    def hand_back(
        self,
        *,
        delivery_id: UUID,
        correlation_id: UUID,
        record: ModelDelegationHandBack,
    ) -> None:
        """Keep what the run had done, for the delivery that takes it up again."""
        prefix = f"{HAND_BACK_PREFIX}{delivery_id}:"
        ordinal = max(self._side_rows(str(correlation_id), prefix), default=0) + 1
        self._insert_only(
            f"{prefix}{ordinal}",
            str(correlation_id),
            record.model_dump_json(),
            datetime.now(UTC).isoformat(),
        )

    def hand_backs(self, *, delivery_id: UUID, correlation_id: UUID) -> int:
        """How many stops handed this command back."""
        return max(
            self._side_rows(str(correlation_id), f"{HAND_BACK_PREFIX}{delivery_id}:"),
            default=0,
        )

    def take_back(
        self, *, delivery_id: UUID, correlation_id: UUID
    ) -> ModelDelegationHandBack | None:
        """Win the latest hand-back, or ``None`` when another delivery holds it."""
        back = self._side_rows(str(correlation_id), f"{HAND_BACK_PREFIX}{delivery_id}:")
        if not back:
            return None
        ordinal = max(back)
        token = f"{datetime.now(UTC).isoformat()}#{uuid4().hex}"
        rows = self._insert_only(
            f"{TAKE_BACK_PREFIX}{delivery_id}:{ordinal}",
            str(correlation_id),
            "taken",
            token,
        )
        if not rows or str(rows[0].get(_CLAIMED_AT_COLUMN, "")) != token:
            return None
        return ModelDelegationHandBack.model_validate_json(
            str(back[ordinal].get("terminal_json", ""))
        )

    def _handed_back(
        self,
        delivery_id: UUID,
        claimed_at: datetime,
        context: ModelDelegationReapContext,
    ) -> ModelStalledDelegationClaim:
        """The claim with its bound measured from its latest hand-back or take.

        The window is the one the first claim set (budget plus reaper grace), so
        no second bound exists. A run waiting for the next runtime, or running
        on it, is not closed by the clock of the runtime that stopped.
        """
        correlation_id = str(context.correlation_id)
        back = self._side_rows(correlation_id, f"{HAND_BACK_PREFIX}{delivery_id}:")
        if not back:
            return ModelStalledDelegationClaim(delivery_id, claimed_at, context)
        taken = self._side_rows(correlation_id, f"{TAKE_BACK_PREFIX}{delivery_id}:")
        latest = max(
            datetime.fromisoformat(str(row[_CLAIMED_AT_COLUMN]).split("#")[0])
            for row in (*back.values(), *taken.values())
        )
        deadline_at = max(
            context.deadline_at, latest + (context.deadline_at - claimed_at)
        )
        return ModelStalledDelegationClaim(
            delivery_id,
            claimed_at,
            context.model_copy(update={"deadline_at": deadline_at}),
            hand_backs=max(back),
        )

    def _pending_claims(
        self, filters: dict[str, object]
    ) -> list[ModelStalledDelegationClaim]:
        stalled: list[ModelStalledDelegationClaim] = []
        for row in self._database().query(CLAIMS_TABLE, filters):
            key = str(row.get(_DELIVERY_COLUMN, ""))
            if key.startswith(_SIDE_ROW_PREFIXES):
                continue
            if key in self._without_context:
                continue
            try:
                delivery_id = UUID(key)
                contexts = self._database().query(
                    CLAIMS_TABLE,
                    {_DELIVERY_COLUMN: f"{REAP_CONTEXT_PREFIX}{delivery_id}"},
                )
                if not contexts:
                    self._without_context.add(key)
                    continue
                context = ModelDelegationReapContext.model_validate_json(
                    str(contexts[0].get("terminal_json", ""))
                )
                claimed_at = datetime.fromisoformat(
                    str(contexts[0][_CLAIMED_AT_COLUMN])
                )
                if claimed_at.tzinfo is None or claimed_at.utcoffset() is None:
                    continue
                stalled.append(self._handed_back(delivery_id, claimed_at, context))
            except Exception:
                # A legacy or unreadable context cannot establish a reap deadline.
                continue
        stalled.sort(key=lambda claim: claim.context.deadline_at)
        return stalled

    def closed_run(
        self, *, correlation_id: UUID
    ) -> tuple[UUID, dict[str, object]] | None:
        """The one command on this correlation and the terminal it holds."""
        rows = self._database().query(
            CLAIMS_TABLE, {"correlation_id": str(correlation_id)}
        )
        deliveries: list[UUID] = []
        for row in rows:
            try:
                deliveries.append(UUID(str(row[_DELIVERY_COLUMN])))
            except (KeyError, ValueError):
                continue
        if len(deliveries) != 1:
            return None
        slot = self._database().query(
            CLAIMS_TABLE,
            {_DELIVERY_COLUMN: f"{TERMINAL_SLOT_PREFIX}{deliveries[0]}"},
        )
        held = _decode_terminal(slot[0].get("terminal_json")) if slot else None
        return None if held is None else (deliveries[0], held)

    def keep_late_answer(self, answer: ModelDelegationLateAnswer) -> None:
        """Store one late answer per command; a redelivery changes nothing."""
        self._insert_only(
            f"{LATE_EVIDENCE_PREFIX}{answer.delivery_id}:answer",
            str(answer.correlation_id),
            answer.model_dump_json(),
            datetime.now(UTC).isoformat(),
        )

    def late_answer(self, *, correlation_id: UUID) -> ModelDelegationLateAnswer | None:
        """Read a kept late answer by run correlation id, with its run's status.

        A run whose one terminal is completed has no late answer.
        """
        rows = self._database().query(
            CLAIMS_TABLE, {"correlation_id": str(correlation_id)}
        )
        for row in rows:
            key = str(row.get(_DELIVERY_COLUMN, ""))
            if not (key.startswith(LATE_EVIDENCE_PREFIX) and key.endswith(":answer")):
                continue
            answer = ModelDelegationLateAnswer.model_validate_json(
                str(row.get("terminal_json", ""))
            )
            slot = self._database().query(
                CLAIMS_TABLE,
                {_DELIVERY_COLUMN: f"{TERMINAL_SLOT_PREFIX}{answer.delivery_id}"},
            )
            held = _decode_terminal(slot[0].get("terminal_json")) if slot else None
            data = None if held is None else held.get("data")
            status = str(data.get("status", "")) if isinstance(data, dict) else "open"
            if status == "completed":
                return None
            return answer.model_copy(update={"run_status": status})
        return None

    def pending_claims(
        self, *, correlation_id: UUID
    ) -> list[ModelStalledDelegationClaim]:
        # Include finished commands when deciding ambiguity: a delayed duplicate
        # inner result must not answer a new command reusing the correlation.
        deliveries: list[UUID] = []
        for row in self._database().query(
            CLAIMS_TABLE, {"correlation_id": str(correlation_id)}
        ):
            try:
                deliveries.append(UUID(str(row[_DELIVERY_COLUMN])))
            except (KeyError, ValueError):
                continue
        if len(deliveries) != 1:
            return []
        return self._pending_claims(
            {"terminal_json": "", _DELIVERY_COLUMN: str(deliveries[0])}
        )

    def stalled_claims(
        self, *, now: datetime, limit: int
    ) -> list[ModelStalledDelegationClaim]:
        return [
            claim
            for claim in self._pending_claims({"terminal_json": ""})
            if claim.context.deadline_at <= now
        ][: max(0, limit)]

    def reap(
        self, *, delivery_id: UUID, terminal: dict[str, object]
    ) -> ModelDelegationReapOutcome:
        outcome = self._slot(delivery_id, terminal)
        held = terminal if outcome.won else outcome.held or {}
        if held:
            # An undecodable winner is left unmarked so the next tick retries.
            self._copy_terminal(delivery_id, held)
        return ModelDelegationReapOutcome(won=outcome.won, terminal=held)


def default_claim_db_path() -> Path:
    """The local claim store, under the runtime's declared state root.

    OMN-19654: this used to sit beside the evidence store, whose location is
    derived from ``Path.home()``. A deployed runtime pod has ``HOME=/`` on a
    read-only root filesystem, so on the onex-lab lane every bus delivery
    tried to create ``/.omninode`` and terminalized ``OSError: [Errno 30]
    Read-only file system``. A claim is only made for a bus delivery, i.e. by
    a running runtime, and a running runtime declares where its writable
    state lives, so the store is resolved from that declaration and raises
    :class:`~omnimarket.config.state_root.OnexStateRootUnconfiguredError`
    when there is none.

    It is still NOT the evidence file. Control state and evidence are
    different things and are kept in different places on purpose: sharing
    the evidence file would couple this store's lifecycle to the evidence
    target's, so clearing one to reset a local install would silently reopen
    the double-bill.
    """
    from omnimarket.config.state_root import resolve_onex_state_root

    state_root = resolve_onex_state_root(purpose="the delegate-skill claim store")
    return state_root / "delegation" / "delegation_claims.sqlite"


def resolve_delegation_claim_store() -> DelegationClaimPort:
    """Resolve the claim port against the configured substrate.

    Follows the projection binding overlay exactly as the evidence target
    does, so a deployment pointing delegation at Postgres gets its claims
    there too, and falls back to a local SQLite file of its own otherwise,
    under the runtime's declared state root (OMN-19654).
    """
    from omnimarket.config.state_root import OnexStateRootUnconfiguredError
    from omnimarket.nodes.node_delegate_skill_orchestrator.ports.evidence_db_resolution import (
        _adapter_for_dsn,
    )
    from omnimarket.projection.runner import (
        projection_runtime_binding_from_overlay_env,
    )
    from omnimarket.projection.sqlite_database import (
        SqliteDatabaseAdapter,
        verify_sqlite_store_header,
    )

    binding = projection_runtime_binding_from_overlay_env()
    if binding is None:
        # OMN-19174: refuse a corrupt claims store at handler build/startup
        # when a state root is declared. The bus-less CLI still defers the
        # unconfigured-root refusal to its first claim (OMN-19654).
        try:
            db_path = default_claim_db_path()
        except OnexStateRootUnconfiguredError:
            pass
        else:
            verify_sqlite_store_header(db_path)
        # Database construction stays deferred, so an absent state root is
        # refused at the first claim rather than handler build (OMN-19654).
        return DelegationClaimPort(
            resolve_database=lambda: SqliteDatabaseAdapter(default_claim_db_path())
        )
    # OMN-19661: pinned to the schema the contract declares. The table name
    # stays bare (the adapter refuses a dotted one), and no role or database on
    # a deployed lane sets a search_path, so without the pin every claim here
    # resolved to `public`, where the table does not exist.
    return DelegationClaimPort(
        _adapter_for_dsn(
            binding.resolve_database_url(), postgres_schema=claims_schema()
        ),
        survives_process=True,
    )


_CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract.yaml"

# The part of the bus that leaves a cancelled delivery's offset where it is.
_FAILED_DELIVERY_SETTLER = (
    "omnibase_infra.models.event_bus.model_failed_delivery_settler"
)


def bus_redelivers_cancelled_delivery() -> bool:
    """Whether the installed bus delivers a cancelled delivery again (OMN-28148).

    An older bus moves the offset past it, so a run handed back on that bus gets
    no terminal. The package version does not tell the two apart; this module,
    which only the newer bus has, does.
    """
    try:
        importlib.import_module(_FAILED_DELIVERY_SETTLER)
    except ImportError:
        return False
    return True


def _contract_mapping(contract_path: Path) -> object:
    """``contract.yaml`` parsed, the one place this port reads it."""
    import yaml

    return yaml.safe_load(contract_path.read_text(encoding="utf-8"))


@lru_cache(maxsize=4)
def failed_delivery_redelivers(contract_path: Path = _CONTRACT_PATH) -> bool:
    """Whether ``contract.yaml`` lets a cut delivery run again (OMN-19260).

    The bus reads the same key; an absent one means it delivers again. A value
    that is not the boolean ``true`` is read as declined, so a malformed
    declaration never repeats a run.
    """
    raw = _contract_mapping(contract_path)
    declared = raw.get("failed_delivery") if isinstance(raw, dict) else None
    if declared is None:
        return True
    return isinstance(declared, dict) and declared.get("redeliver", True) is True


def claims_schema(contract_path: Path = _CONTRACT_PATH) -> str:
    """The schema ``contract.yaml`` declares for :data:`CLAIMS_TABLE`.

    Read from ``db_io.db_tables`` rather than restated here, so the relation
    the port writes and the relation the migration and the grant name cannot
    drift apart. Exactly one entry must declare the table, with a schema;
    anything else is refused, because a guessed schema is how a claim lands
    in a relation nobody granted or migrated.
    """
    raw = _contract_mapping(contract_path)
    tables = raw.get("db_io", {}).get("db_tables", []) if isinstance(raw, dict) else []
    declared = [
        entry
        for entry in tables
        if isinstance(entry, dict) and entry.get("name") == CLAIMS_TABLE
    ]
    if len(declared) != 1 or not str(declared[0].get("schema") or "").strip():
        raise ValueError(
            f"{contract_path} must declare exactly one db_io.db_tables entry for "
            f"{CLAIMS_TABLE!r} with a schema; found {declared!r}"
        )
    return str(declared[0]["schema"]).strip()


__all__ = [
    "CLAIMS_TABLE",
    "HAND_BACK_PREFIX",
    "LATE_EVIDENCE_PREFIX",
    "REAP_CONTEXT_PREFIX",
    "TERMINAL_SLOT_PREFIX",
    "DelegationClaimPort",
    "ModelDelegationClaimOutcome",
    "ModelDelegationReapOutcome",
    "ModelDelegationTerminalOutcome",
    "ModelStalledDelegationClaim",
    "ProtocolDelegationHandBackPort",
    "ProtocolDelegationIdempotencyPort",
    "ProtocolDelegationReaperPort",
    "ProtocolDelegationRecoveryPort",
    "bus_redelivers_cancelled_delivery",
    "claim_store_call",
    "claims_schema",
    "default_claim_db_path",
    "failed_delivery_redelivers",
    "resolve_delegation_claim_store",
]
