# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill's shared work queue and its one lease per work item.

Any lab host may run the fill, so the queue of work cannot be a file on one machine. It is held as rows of the fill's
own conditional store (``ProtocolFloorStateStore``; the shared table on a live deployment): one index row listing the
queued keys and one lease row per key. A lease is an insert-if-absent write (version 0 is "no row"), so of two placers
racing on one key exactly one write lands. A lease that is not completed lapses after ``lease_ttl_seconds`` and the
next placer takes it over with a conditional write on the version it read; a completed key is never leased again.

A key may carry a document (the work itself), written before the key is listed, so a load that stops half way
is completed by the next one. Every row change is a conditional write by the row's holder. A line is marked started
before it is sent, and the mark outlives a lapsed lease, so a placer that takes the line over knows a send was attempted
and can look for its lane first. ``release`` puts a line back (after a delay, with its reason), ``refuse`` ends it with
its reason, and a held line is stored with why it is held and when the hold ends: it is not placeable until that time or
``activate``.

A work item whose document carries ``priority: P0`` on a line of its own is pending before every item that does not;
load order holds within each of the two.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_queue_census import (
    ModelFloorQueueCensus,
    ModelFloorQueueCensusRequest,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateBulkReader,
    ProtocolFloorStateStore,
)

INDEX_KEY = "workqueue:index"
LEASE_PREFIX = "workqueue:lease:"
DOCUMENT_PREFIX = "workqueue:document:"
READING_PREFIX = "workqueue:reading:"
STATE_QUEUED = "queued"
STATE_LEASED = "leased"
STATE_HELD = "held"
STATE_RELEASED = "released"
STATE_REFUSED = "refused"
STATE_DONE = "done"
_CLOSED = frozenset({STATE_DONE, STATE_REFUSED, STATE_HELD})
# What a line's history keeps across leases: how often it was tried and reopened, and whether a send was attempted.
_CARRIED = ("attempts", "restarts", "started_at", "host_state_ends")
# What a send leaves on its row, kept through release, reopen and every closing: the number of the send, how its start
# ended, the hold the line is in and the status rows that are still owed for it, oldest first.
_SEND_KEYS = (
    "send_no",
    "send_ticket",
    "send_prs",
    "ended_send",
    "start",
    "held_reason",
    "held_send",
    "owed",
    "second",
    "crash",
    "launching",
)
# What a second start is waiting on: the kept proof of its send, and the kept crash. Neither outlives a closing.
_PENDING_KEYS = ("second", "crash", "launching")
START_UNRESOLVED = "unresolved"
START_STARTED = "started"
START_FAILED = "failed"
START_RETIRED = "retired"
HELD = "held"
_MAX_ATTEMPTS = 50
# The paragraph the lane queue appends to a line's brief when its lane ended; the digest ignores it.
END_MARK = "Previous end of this lane"
_ENDED_PREFIX = "ended-"
# The declared P0 mark: a whole line of the work's document.
_P0_MARK = re.compile(r"^[ \t]*priority:[ \t]*P0[ \t]*$", re.MULTILINE | re.IGNORECASE)


class NotBeforeError(ValueError):
    """A ``not_before`` that cannot be trusted: it carries no UTC offset, or it is asked of a held line."""


class HoldError(ValueError):
    """A hold without both its reason and its end, or a reason or end given for a line that is not held."""


def _utc(when: datetime, name: str = "not_before") -> datetime:
    if when.tzinfo is None or when.utcoffset() is None:
        raise NotBeforeError(
            f"{name}-needs-utc-offset: a naive time is never read as host time"
        )
    return when.astimezone(UTC)


def awaits_second_start(row: Mapping[str, Any]) -> bool:
    """Whether the line was put back to be started a second time and that start has not happened: its send and the
    proof of it stay on the row, and only a last look at the record allows the start."""
    second = row.get("second")
    return (
        isinstance(second, Mapping)
        and second.get("send_no") == int(row.get("send_no", 0))
        and row.get("start") != START_UNRESOLVED
        and bool(row.get("started_at"))
    )


def is_unresolved(row: Mapping[str, Any]) -> bool:
    """Whether a numbered send of the line has no recorded outcome. A row written before sends were numbered carries no
    ``start``: it is never unresolved and keeps the rule it was sent under. One that was refused is over."""
    return row.get("start") == START_UNRESOLVED and row.get("state") != STATE_REFUSED


class HandlerFloorFillWorkQueue:
    """Queue and lease operations over the shared conditional store; the store holds the queue's state."""

    #: Read from the queue that is handed in by a step that may not import this module.
    state_queued: ClassVar[str] = STATE_QUEUED
    state_leased: ClassVar[str] = STATE_LEASED
    state_released: ClassVar[str] = STATE_RELEASED
    state_refused: ClassVar[str] = STATE_REFUSED
    state_done: ClassVar[str] = STATE_DONE
    start_started: ClassVar[str] = START_STARTED
    start_failed: ClassVar[str] = START_FAILED
    unresolved = staticmethod(is_unresolved)
    second_start = staticmethod(awaits_second_start)

    def __init__(
        self,
        *,
        store: ProtocolFloorStateStore,
        now: Callable[[], datetime],
        lease_ttl_seconds: int,
    ) -> None:
        self._store = store
        self._now = now
        self._ttl_seconds = lease_ttl_seconds
        #: The umbrella ticket set the pass using this queue read, once; None reads it per line.
        self.umbrella_tickets: tuple[str, ...] | None = None

    def handle(self, request: ModelFloorQueueCensusRequest) -> ModelFloorQueueCensus:
        """How many queued keys are in each state."""
        return ModelFloorQueueCensus(counts=self.counts())

    def _index(self) -> tuple[list[str], int]:
        read = self._store.load(INDEX_KEY)
        items = json.loads(read.payload) if read.payload else []
        return [str(i) for i in items], read.version

    def _lease_row(self, item: str) -> tuple[dict[str, Any] | None, int]:
        read = self._store.load(LEASE_PREFIX + item)
        return (json.loads(read.payload) if read.payload else None), read.version

    def enqueue(self, items: Iterable[str]) -> int:
        """Add keys not yet queued; answers how many were new. Re-importing the same keys adds nothing."""
        wanted = list(dict.fromkeys(i for i in items if i))
        for _ in range(_MAX_ATTEMPTS):
            held, version = self._index()
            new = [i for i in wanted if i not in held]
            if not new:
                return 0
            if self._store.compare_and_set(
                INDEX_KEY, version, version + 1, json.dumps(held + new)
            ):
                return len(new)
        raise RuntimeError("queue-index-contended")

    def import_file(self, path: str) -> int:
        """Move a queue file (one key per line; blank lines and ``#`` lines skipped) into the shared store."""
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        return self.enqueue(
            line.strip()
            for line in lines
            if line.strip() and not line.strip().startswith("#")
        )

    def row(self, item: str) -> dict[str, Any] | None:
        """The item's row as stored, or None while it was never leased, held or settled."""
        return self._lease_row(item)[0]

    def rows(self) -> dict[str, dict[str, Any]]:
        """Every queued key with its row, in queue order (an empty row for a key nothing happened to yet)."""
        held, _ = self._index()
        found = self._payloads(LEASE_PREFIX, held)
        return {item: json.loads(found[item]) if item in found else {} for item in held}

    def documents(self) -> dict[str, str]:
        """The work of every queued key that carries a document, in any state and in queue order, read at once."""
        held, _ = self._index()
        found = self._payloads(DOCUMENT_PREFIX, held)
        return {item: str(json.loads(found[item])) for item in held if item in found}

    def _payloads(self, prefix: str, items: Sequence[str]) -> dict[str, str]:
        """The stored payload of each item's ``prefix`` row; an item with none is left out. One read on a bulk store."""
        keys = {item: prefix + item for item in items}
        if isinstance(self._store, ProtocolFloorStateBulkReader):
            read = self._store.load_many(list(keys.values()))
        else:
            read = {key: self._store.load(key) for key in keys.values()}
        return {
            item: payload
            for item, key in keys.items()
            if key in read and (payload := read[key].payload)
        }

    def counts(self) -> dict[str, int]:
        """How many keys are in each state."""
        rows = self.rows().values()
        return dict(
            Counter(
                STATE_QUEUED
                if r.get("state") == STATE_HELD and not self._is_closed(r)
                else str(r.get("state", STATE_QUEUED))
                for r in rows
            )
        )

    def _is_closed(self, row: Mapping[str, Any]) -> bool:
        """Whether no placer may take the row. A hold whose end has passed is over; a row that names no end stays held."""
        if row.get("state") != STATE_HELD:
            return row.get("state") in _CLOSED
        until = row.get("held_until")
        return not until or datetime.fromisoformat(str(until)) > self._now()

    def pending(
        self, rows: Mapping[str, Mapping[str, Any]] | None = None
    ) -> tuple[str, ...]:
        """The queued keys that are neither placed, refused nor still held: the P0 ones first, each group in queue order.

        ``rows`` is a reading the caller already took with ``rows()``: the live store answers one key at a time, so a
        caller that asks several questions of one moment reads once.
        """
        read = self.rows() if rows is None else rows
        waiting = [item for item, row in read.items() if not self._is_closed(row)]
        return tuple(sorted(waiting, key=lambda item: not self.is_p0(item)))

    def is_p0(self, item: str) -> bool:
        """Whether the item's document declares the P0 mark.

        A lane line writes its line breaks as a literal ``\\n`` between tab cells. The paragraph the queue appends when a
        lane ends quotes that lane's own words, so it never marks a line."""
        base = (self.document(item) or "").replace("\\n", "\n").replace("\t", "\n")
        return bool(_P0_MARK.search(base.partition("\n\n" + END_MARK)[0]))

    def document(self, item: str) -> str | None:
        """The item's work, or None when it carries none."""
        payload = self._store.load(DOCUMENT_PREFIX + item).payload
        return None if payload is None else str(json.loads(payload))

    def repair_document(self, item: str, send_no: int, text: str) -> bool:
        """Write the item's work for the disposition of send ``send_no``; False when that send can no longer be
        disposed of. The document's version is read before the row, and ``mark_started`` moves it, so a writer that
        read before a later send cannot write after it."""
        key = DOCUMENT_PREFIX + item
        read = self._store.load(key)
        row, _ = self._lease_row(item)
        if row is None or not self._disposable(row, send_no):
            return False
        if read.payload is not None and json.loads(read.payload) == text:
            return True
        return self._store.compare_and_set(
            key, read.version, read.version + 1, json.dumps(text)
        )

    def _touch_document(self, item: str) -> None:
        key = DOCUMENT_PREFIX + item
        read = self._store.load(key)
        if read.payload is not None:
            self._store.compare_and_set(
                key, read.version, read.version + 1, read.payload
            )

    def put_document(self, item: str, text: str) -> None:
        """Write the item's work; the last writer wins."""
        for _ in range(_MAX_ATTEMPTS):
            read = self._store.load(DOCUMENT_PREFIX + item)
            if read.payload is not None and json.loads(read.payload) == text:
                return
            if self._store.compare_and_set(
                DOCUMENT_PREFIX + item, read.version, read.version + 1, json.dumps(text)
            ):
                return
        raise RuntimeError("queue-document-contended")

    def enqueue_documents(
        self,
        documents: Mapping[str, str],
        *,
        held: bool = False,
        hold_reason: str = "",
        held_until: datetime | None = None,
        not_before: datetime | None = None,
    ) -> int:
        """Load keys with their work; answers how many were new. ``held`` stores them without making them placeable.

        A hold needs ``hold_reason`` and ``held_until`` (a time with a UTC offset), else ``HoldError`` and nothing is
        stored; loading a held key again replaces both.

        ``not_before`` (a time with a UTC offset; a naive one raises ``NotBeforeError``) stores each new key as a
        released row that ``lease`` refuses until that time. A key that already holds a released row has its
        ``not_before`` raised to the later of the two, never lowered; a key in any other state is left as it is."""
        gate = None if not_before is None else _utc(not_before)
        if gate is not None and held:
            raise NotBeforeError("not_before-with-held: a held line takes held_until")
        hold = self.hold_row(held, hold_reason, held_until)
        for item, text in documents.items():
            if self.row(item) is None or not held:
                self.put_document(item, text)
            if hold is not None:
                self._hold(item, hold)
            elif gate is not None:
                self._gate(item, gate)
        return self.enqueue(documents)

    @staticmethod
    def hold_row(
        held: bool, reason: str, until: datetime | None
    ) -> dict[str, str] | None:
        """The row a held line is stored as, or None for a line that is not held; ``HoldError`` when they disagree."""
        if not held:
            if reason or until is not None:
                raise HoldError("a reason or an end of a hold is only for a held line")
            return None
        if not reason.strip() or until is None:
            raise HoldError(
                "a held line needs the reason it is held and the time the hold ends"
            )
        return {
            "state": STATE_HELD,
            "reason": reason.strip(),
            "held_until": _utc(until, "held_until").isoformat(),
        }

    def _hold(self, item: str, hold: Mapping[str, str]) -> None:
        """Write ``hold`` on a new or already held row; a line in any other state is left as it is."""
        for _ in range(_MAX_ATTEMPTS):
            row, version = self._lease_row(item)
            if row is not None and row.get("state") != STATE_HELD:
                return
            if self._write(item, version, {**_carried(row), **hold}):
                return
        raise RuntimeError("queue-row-contended")

    def _gate(self, item: str, gate: datetime) -> None:
        """Write ``gate`` as the row's ``not_before`` when the row is new or released with an earlier one."""
        for _ in range(_MAX_ATTEMPTS):
            row, version = self._lease_row(item)
            if row is None:
                fresh = {"state": STATE_RELEASED, "not_before": gate.isoformat()}
            elif row.get("state") == STATE_RELEASED:
                held_until = row.get("not_before")
                if held_until and datetime.fromisoformat(str(held_until)) >= gate:
                    return
                fresh = {**row, "not_before": gate.isoformat()}
            else:
                return
            if self._write(item, version, fresh):
                return
        raise RuntimeError("queue-row-contended")

    def activate(self, items: Iterable[str] | None = None) -> int:
        """Make held keys placeable, all of them when ``items`` is None; a key named here is also taken back from refused.

        A refused key resent with its document unchanged keeps its attempts and restarts; an edited one starts fresh.
        A key refused as ``ended-*`` with its base text unchanged stays refused. Answers how many changed."""
        wanted = None if items is None else set(items)
        closed = {STATE_HELD} if wanted is None else {STATE_HELD, STATE_REFUSED}
        changed = 0
        for item in self.rows() if wanted is None else wanted:
            row, version = self._lease_row(item)
            row = row or {}
            if row.get("state") in closed:
                same = row.get("document") == self._digest(item)
                if (
                    same
                    and row.get("state") == STATE_REFUSED
                    and str(row.get("reason", "")).startswith(_ENDED_PREFIX)
                ):
                    continue
                kept = _carried(row) if same and "document" in row else {}
                sends: dict[str, Any] = {
                    k: row[k] for k in ("send_no", "owed") if k in row
                }
                changed += self._write(
                    item, version, {**sends, **kept, "state": STATE_RELEASED}
                )
        return changed

    def lease(self, item: str, placer: str, *, send_no: int | None = None) -> bool:
        """Take the one lease of ``item`` for ``placer``; False when another holds it live, it waits or it is closed.

        With ``send_no``, also False when the row is at another send than the one the caller decided on."""
        row, version = self._lease_row(item)
        now = self._now()
        if send_no is not None and int((row or {}).get("send_no", 0)) != send_no:
            return False
        if row is not None:
            if self._is_closed(row):
                return False
            until = row.get("expires_at") or row.get("not_before")
            if until and datetime.fromisoformat(str(until)) > now:
                return False
        return self._write(
            item,
            version,
            {
                **_carried(row),
                "holder": placer,
                "state": STATE_LEASED,
                "expires_at": self._lapses_at(),
            },
        )

    def held_by(
        self, placer: str, rows: Mapping[str, Mapping[str, Any]] | None = None
    ) -> tuple[str, ...]:
        """The keys ``placer`` holds a live lease on, in queue order (what a repeated step resumes); ``rows`` as in ``pending``."""
        now = self._now()
        read = self.rows() if rows is None else rows
        return tuple(
            item
            for item, row in read.items()
            if row.get("state") == STATE_LEASED
            and row.get("holder") == placer
            and datetime.fromisoformat(str(row["expires_at"])) > now
        )

    def mark_started(
        self,
        item: str,
        placer: str,
        *,
        ticket: str | None = None,
        prs: Sequence[str] | None = None,
    ) -> bool:
        """Record that ``placer`` is about to send ``item``; False when it lost the lease or a send was attempted.

        ``ticket`` and ``prs`` are those of the text being sent: they are stored with the send, so a line loaded again
        while the send is open changes neither."""
        row, version = self._mine(item, placer)
        if row is None or (row.get("started_at") and not awaits_second_start(row)):
            return False
        now = self._now().astimezone(UTC).isoformat()
        dropped = ("held_reason", "held_send", "send_prs", *_PENDING_KEYS)
        kept = {k: v for k, v in row.items() if k not in dropped}
        # A second start is counted here, once, at the launch; what it counted is kept in case the runner refuses it.
        if second := row.get("second"):
            kept["launching"] = second
            for name, more in second.get("charge", {}).items():
                kept[name] = int(kept.get(name, 0)) + int(more)
        ticket = self._ticket_of(item) if ticket is None else ticket
        sent = {} if prs is None else {"send_prs": list(prs)}
        self._touch_document(item)
        return self._write(
            item,
            version,
            {
                **kept,
                "started_at": now,
                "send_no": int(row.get("send_no", 0)) + 1,
                "send_ticket": ticket,
                **sent,
                "start": START_UNRESOLVED,
                "expires_at": self._lapses_at(),
            },
        )

    def _ticket_of(self, item: str) -> str:
        cells = (self.document(item) or "").split("\t")
        return cells[1].strip() if len(cells) > 1 else ""

    def settle_start(
        self, item: str, send_no: int, start: str, *, notice: str = "", said: str = ""
    ) -> bool:
        """Write how send ``send_no`` of ``item`` ended. False when the row is at another send, is already settled or
        changed under this write, so an old reading never changes a later or a settled send."""
        row, version = self._open_send(item, send_no)
        if row is None:
            return False
        fresh = {k: v for k, v in row.items() if k != "held_reason"}
        fresh["start"] = start
        self._owe_end(fresh, item, row, start)
        if notice:
            self._owe(fresh, item, row, notice, said)
        return self._write(item, version, fresh)

    def hold(self, item: str, send_no: int, reason: str) -> bool:
        """Record that send ``send_no`` of ``item`` is held; it owes one status row, not one a pass."""
        row, version = self._open_send(item, send_no)
        if row is None:
            return False
        fresh = {**row, "held_reason": reason, "start": START_UNRESOLVED}
        if row.get("held_send") != send_no:
            fresh["held_send"] = send_no
            self._owe(fresh, item, row, HELD, reason)
        return fresh == row or self._write(item, version, fresh)

    def keep_crash(self, item: str, send_no: int, crash: Mapping[str, Any]) -> bool:
        """Keep the crash or partial end of send ``send_no`` with it until it is disposed of; a newer one replaces it."""
        row, version = self._lease_row(item)
        if row is None or not self._disposable(row, send_no):
            return False
        held = row.get("crash") or {}
        if held.get("send_no") == send_no and held["at"] >= crash["at"]:
            return True
        return self._write(
            item, version, {**row, "crash": {**crash, "send_no": send_no}}
        )

    def mark_second(self, item: str, send_no: int, proof: Mapping[str, Any]) -> bool:
        """Keep with send ``send_no`` the proof on which it may be started a second time. Nothing is put back by this."""
        row, version = self._lease_row(item)
        if row is None or not self._disposable(row, send_no):
            return False
        fresh = {**row, "second": {**proof, "send_no": send_no}}
        return fresh == row or self._write(item, version, fresh)

    def unverify(self, item: str, placer: str) -> bool:
        """The last look did not allow the second start: the line is held again with its send open, and nothing is
        counted."""
        row, version = self._mine(item, placer)
        if row is None or not awaits_second_start(row):
            return False
        dropped = ("holder", "expires_at", "not_before", "ended_send", "reason")
        kept = {k: v for k, v in row.items() if k not in dropped}
        return self._write(
            item,
            version,
            {
                **kept,
                "state": STATE_DONE,
                "start": START_UNRESOLVED,
                "placed_at": row["started_at"],
            },
        )

    def dispose(
        self,
        item: str,
        send_no: int,
        *,
        state: str,
        reason: str,
        attempts: int | None = None,
        restarts: int = 0,
        host_state_ends: int = 0,
        delay_seconds: int | None = None,
        notice: str = "",
        said: str = "",
    ) -> bool:
        """Settle send ``send_no`` and say what becomes of the line, its charge included, in one conditional write.

        No ``attempts`` adds no charge and no ``delay_seconds`` adds no delay.

        A pass that dies before it leaves the send open to be judged again; one that dies after it leaves nothing to
        do. False when the row is at another send, a placer holds it, it is refused or already put back, this send was
        already disposed of, or the row changed under this write. ``notice`` (with the words ``said``) is owed to the
        ledger in this same write."""
        row, version = self._lease_row(item)
        if row is None or not self._disposable(row, send_no):
            return False
        fresh: dict[str, Any] = {k: row[k] for k in _SEND_KEYS if k in row}
        fresh.pop("held_reason", None)
        fresh.pop("crash", None)
        charge = {
            "attempts": attempts or 0,
            "restarts": restarts,
            "host_state_ends": host_state_ends,
        }
        second = fresh.pop("second", None)
        # A put-back with a kept proof keeps the send on the row: the second start and its charge wait for the launch.
        if state == STATE_RELEASED and second and second.get("send_no") == send_no:
            fresh["second"] = {
                **second,
                "charge": {k: v for k, v in charge.items() if v},
            }
            fresh["started_at"] = row["started_at"]
            charge = dict.fromkeys(charge, 0)
        fresh |= {
            **{k: int(row.get(k, 0)) + more for k, more in charge.items()},
            "state": state,
            "reason": reason,
            "ended_send": send_no,
        }
        if state == STATE_DONE:
            fresh |= {k: row[k] for k in ("placed_at", "started_at") if k in row}
            fresh["start"] = START_STARTED
        else:
            fresh["start"] = START_FAILED
        if state == STATE_REFUSED:
            fresh["document"] = self._digest(item)
        if state == STATE_RELEASED:
            not_before = self._now() + timedelta(seconds=delay_seconds or 0)
            fresh["not_before"] = not_before.astimezone(UTC).isoformat()
        self._owe_end(fresh, item, row, fresh["start"])
        if notice:
            self._owe(fresh, item, row, notice, said)
        return self._write(item, version, fresh)

    def _disposable(self, row: Mapping[str, Any], send_no: int) -> bool:
        return (
            int(row.get("send_no", 0)) == send_no
            and self.live_holder(row) is None
            and row.get("state") != STATE_REFUSED
            and row.get("start") not in (START_FAILED, START_RETIRED)
            and row.get("ended_send") != send_no
        )

    def _open_send(self, item: str, send_no: int) -> tuple[dict[str, Any] | None, int]:
        row, version = self._lease_row(item)
        if (
            row is None
            or int(row.get("send_no", 0)) != send_no
            or not is_unresolved(row)
        ):
            return None, version
        return row, version

    def _owe(
        self,
        fresh: dict[str, Any],
        item: str,
        row: Mapping[str, Any],
        state: str,
        reason: str,
    ) -> None:
        """Owe the status row of ``state``; every value it is written from is fixed here."""
        transition = f"{item}/{int(row.get('send_no', 0))}/{state}"
        owed = list(fresh.get("owed", row.get("owed", ())))
        if any(entry["id"] == transition for entry in owed):
            return
        sent = row.get("started_at") or next(
            (entry["sent"] for entry in reversed(owed)), None
        )
        owed.append(
            {
                "id": transition,
                "sent": sent,
                "ticket": row.get("send_ticket") or self._ticket_of(item),
                "at": self._now().astimezone(UTC).isoformat(),
                "reason": reason,
            }
        )
        fresh["owed"] = owed

    def _owe_end(
        self,
        fresh: dict[str, Any],
        item: str,
        row: Mapping[str, Any],
        state: str,
    ) -> None:
        """A send that was held owes a second status row when it ends."""
        if row.get("held_send") != int(row.get("send_no", 0)):
            return
        fresh.pop("held_send", None)
        self._owe(fresh, item, row, state, f"the send ended {state}")

    def clear_pending(self, item: str, transition: str) -> bool:
        """The status row of ``transition`` was accepted; only the matching one is cleared."""
        row, version = self._lease_row(item)
        owed = list((row or {}).get("owed", ()))
        left = [entry for entry in owed if entry["id"] != transition]
        if row is None or len(left) == len(owed):
            return False
        fresh = {k: v for k, v in row.items() if k != "owed"}
        if left:
            fresh["owed"] = left
        return self._write(item, version, fresh)

    def readings(self, items: Iterable[str]) -> dict[str, dict[str, Any]]:
        """What the reading step stored of each line: the send it belongs to, the rows, the days read whole, the mark
        the reading reached and the line's place in the turn. One read on a bulk store."""
        found = self._payloads(READING_PREFIX, list(items))
        return {item: json.loads(payload) for item, payload in found.items()}

    def keep_reading(
        self,
        item: str,
        sent: str,
        *,
        rows: Sequence[Mapping[str, Any]] = (),
        day: str | None = None,
        upto: str | None = None,
        turn: str | None = None,
        checked: Mapping[str, str] | None = None,
        full: str = "",
        full_day: str | None = None,
        full_upto: str = "",
        send_no: int = 0,
        done: str = "",
    ) -> bool:
        """Add to what is stored of send ``send_no``, made at ``sent``; a row, once kept, is never dropped.

        A send newer than the stored one starts afresh and an older one changes nothing. Two passes that write at once
        are joined: the losing write reads again and adds to what the other wrote. False when the store kept refusing."""
        key = READING_PREFIX + item
        for _ in range(_MAX_ATTEMPTS):
            read = self._store.load(key)
            held = json.loads(read.payload) if read.payload else {}
            if held and (held["sent"], held.get("send_no", 0)) != (sent, send_no):
                stored = (
                    datetime.fromisoformat(held["sent"]),
                    held.get("send_no", 0),
                )
                if stored > (datetime.fromisoformat(sent), send_no):
                    return True
                held = {}
            fresh: dict[str, Any] = {
                "sent": sent,
                "send_no": send_no,
                "rows": held.get("rows", {})
                | {str(row["raw_row"]): dict(row) for row in rows},
                "days": sorted({*held.get("days", ()), *([day] if day else [])}),
                "upto": max(held.get("upto", ""), upto or ""),
                "turn": max(held.get("turn", ""), turn or ""),
                "checked": held.get("checked", {}) | dict(checked or {}),
                "done": done or held.get("done", ""),
                "full": held.get("full", {}),
            }
            if full:
                # A record of its own per proof: days read before that proof do not count for it.
                before = fresh["full"] if fresh["full"].get("id") == full else {}
                fresh["full"] = {
                    "id": full,
                    "days": sorted(
                        {*before.get("days", ()), *([full_day] if full_day else [])}
                    ),
                    "upto": max(before.get("upto", ""), full_upto),
                }
            if fresh == held or self._store.compare_and_set(
                key, read.version, read.version + 1, json.dumps(fresh)
            ):
                return True
        return False

    def renew(self, item: str, placer: str) -> bool:
        """Start the holder's lease again from now; False when another placer took it over or the line is closed."""
        row, version = self._mine(item, placer)
        if row is None:
            return False
        return self._write(item, version, {**row, "expires_at": self._lapses_at()})

    def clear_started(self, item: str, placer: str) -> bool:
        """Drop the started mark: the holder read that the attempted send left no lane behind."""
        row, version = self._mine(item, placer)
        if row is None:
            return False
        return self._write(
            item, version, {k: v for k, v in row.items() if k != "started_at"}
        )

    def complete(self, item: str, placer: str, reason: str = "") -> bool:
        """Mark ``item`` placed; only the current holder may, so a placer that lost its lease cannot.

        ``reason`` says why a line is done without a placement; it is kept on the row."""
        return self._close(
            item,
            placer,
            STATE_DONE,
            placed_at=self._now().astimezone(UTC).isoformat(),
            **({"reason": reason} if reason else {}),
        )

    def release(
        self,
        item: str,
        placer: str,
        reason: str,
        *,
        delay_seconds: int = 0,
        counted: bool = True,
        refused_code: int | None = None,
    ) -> bool:
        """Put ``item`` back on the queue with its reason, placeable after the delay; ``counted`` adds an attempt."""
        row, version = self._mine(item, placer)
        if row is None:
            return False
        not_before = self._now() + timedelta(seconds=delay_seconds)
        kept = _carried(row)
        launching = kept.pop("launching", None)
        charged = 0
        if (
            launching
            and refused_code is not None
            and row.get("start") == START_UNRESOLVED
        ):
            # The runner refused a second start at once: it did not happen, so nothing of it is counted and the line
            # is still one to start a second time, on the runner's own answer, after a last look.
            sent = datetime.fromisoformat(str(row["started_at"]))
            charge = launching.get("charge", {})
            for name, more in charge.items():
                kept[name] = int(kept.get(name, 0)) - int(more)
            charged = int(charge.get("attempts", 0))
            kept["second"] = {
                "send_no": int(row.get("send_no", 0)),
                "ground": "refused",
                "at": (sent + timedelta(microseconds=1)).isoformat(),
                "code": refused_code,
                "said": reason,
                "charge": charge,
            }
        elif not awaits_second_start(row):
            kept.pop("started_at", None)
        return self._write(
            item,
            version,
            {
                **kept,
                "attempts": int(row.get("attempts", 0))
                - charged
                + (1 if counted else 0),
                **_failed_send(row),
                "state": STATE_RELEASED,
                "reason": reason,
                "not_before": not_before.astimezone(UTC).isoformat(),
            },
        )

    def refuse(self, item: str, placer: str, reason: str) -> bool:
        """End ``item`` unplaced, with its reason; it is never leased again."""
        row, _ = self._mine(item, placer)
        return self._close(
            item,
            placer,
            STATE_REFUSED,
            reason=reason,
            document=self._digest(item),
            **_failed_send(row or {}),
        )

    def retire(self, item: str, placer: str, reason: str) -> bool:
        """End a waiting, held, delayed or refused ``item`` with ``reason``, without leasing it first.

        ``lease`` rejects a held line and one waiting out a delay, so this is one conditional write on the row read:
        False when a placer holds it live, it is done, or the row changed since the read."""
        row, version = self._lease_row(item)
        if row is not None and (
            (row.get("state") == STATE_DONE and not is_unresolved(row))
            or self.live_holder(row) is not None
        ):
            return False
        kept = _carried(row)
        if row is not None and is_unresolved(row):
            kept["start"] = START_RETIRED
            kept.pop("held_reason", None)
            self._owe_end(kept, item, row, START_RETIRED)
        return self._write(
            item,
            version,
            {
                **kept,
                "holder": placer,
                "state": STATE_REFUSED,
                "reason": reason,
                "document": self._digest(item),
            },
        )

    def live_holder(self, row: Mapping[str, Any]) -> str | None:
        """The placer whose lease on ``row`` has not lapsed, else None."""
        if row.get("state") != STATE_LEASED:
            return None
        if datetime.fromisoformat(str(row["expires_at"])) <= self._now():
            return None
        return str(row.get("holder"))

    def reopen(
        self,
        item: str,
        reason: str,
        *,
        counted: bool = True,
        start_failed: bool = False,
    ) -> bool:
        """Put a placed ``item`` back on the queue: its lane never started. Adds one to its restarts, or, when
        ``counted`` is false (the host refused the start), one to its host_state_ends instead. ``start_failed`` takes
        back a send already stored as started: a row read later proves that it did not start."""
        row, version = self._lease_row(item)
        if row is None or row.get("state") != STATE_DONE:
            return False
        return self._write(
            item,
            version,
            {
                **{k: row[k] for k in _SEND_KEYS if k in row},
                **({"start": START_FAILED} if start_failed else {}),
                "attempts": int(row.get("attempts", 0)),
                "restarts": int(row.get("restarts", 0)) + (1 if counted else 0),
                "host_state_ends": int(row.get("host_state_ends", 0))
                + (0 if counted else 1),
                "state": STATE_RELEASED,
                "reason": reason,
            },
        )

    def _close(self, item: str, placer: str, state: str, **extra: str | None) -> bool:
        row, version = self._mine(item, placer)
        if row is None:
            return False
        return self._write(
            item,
            version,
            {
                **{k: v for k, v in _carried(row).items() if k not in _PENDING_KEYS},
                "holder": placer,
                "state": state,
                **extra,
            },
        )

    def _lapses_at(self) -> str:
        return (
            (self._now() + timedelta(seconds=self._ttl_seconds))
            .astimezone(UTC)
            .isoformat()
        )

    def _digest(self, item: str) -> str:
        base = (self.document(item) or "").partition("\n\n" + END_MARK)[0]
        return hashlib.sha256(base.encode()).hexdigest()

    def _mine(self, item: str, placer: str) -> tuple[dict[str, Any] | None, int]:
        """The row and its version while ``placer`` holds it, else None."""
        row, version = self._lease_row(item)
        if (
            row is None
            or row.get("state") != STATE_LEASED
            or row.get("holder") != placer
        ):
            return None, version
        return row, version

    def _write(self, item: str, version: int, row: Mapping[str, Any]) -> bool:
        return self._store.compare_and_set(
            LEASE_PREFIX + item, version, version + 1, json.dumps(dict(row))
        )


def _carried(row: Mapping[str, Any] | None) -> dict[str, Any]:
    return {key: row[key] for key in (*_CARRIED, *_SEND_KEYS) if row and key in row}


def _failed_send(row: Mapping[str, Any]) -> dict[str, str]:
    """A holder that puts its own send back or refuses it has seen it fail; the same write says so."""
    return {"start": START_FAILED} if row.get("start") == START_UNRESOLVED else {}


def lease_next(
    queue: HandlerFloorFillWorkQueue, placer: str, wanted: int
) -> Sequence[str]:
    """Lease up to ``wanted`` pending keys for ``placer``, in ``pending`` order; the keys it won."""
    won: list[str] = []
    for item in queue.pending():
        if len(won) >= wanted:
            break
        if queue.lease(item, placer):
            won.append(item)
    return tuple(won)


__all__: list[str] = [
    "HandlerFloorFillWorkQueue",
    "HoldError",
    "NotBeforeError",
    "lease_next",
]
