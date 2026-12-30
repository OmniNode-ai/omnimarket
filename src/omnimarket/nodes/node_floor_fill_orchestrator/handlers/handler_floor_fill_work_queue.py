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

A load reads a job's four rows once and writes them all in one group write (``load_job``): any claim, start, close,
hold or other load in between makes the write fail, and the job is read and judged again.

A whole priority line ranks work numerically, P0 first and unranked work last. Each rank keeps load order.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_pending import (
    ModelFloorFillPending,
    ModelFloorFillPendingRequest,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ModelStateChange,
    ModelStateRead,
    ProtocolFloorStateBulkReader,
    ProtocolFloorStateGroupWriter,
    ProtocolFloorStateStore,
)

INDEX_KEY = "workqueue:index"
LEASE_PREFIX = "workqueue:lease:"
DOCUMENT_PREFIX = "workqueue:document:"
STATE_QUEUED = "queued"
STATE_LEASED = "leased"
STATE_HELD = "held"
STATE_RELEASED = "released"
STATE_REFUSED = "refused"
STATE_DONE = "done"
_CLOSED = frozenset({STATE_DONE, STATE_REFUSED, STATE_HELD})
# What a line's history keeps across leases: how often it was tried and reopened, and whether a send was attempted.
_CARRIED = ("attempts", "restarts", "started_at", "host_state_ends")
_MAX_ATTEMPTS = 50
# The paragraph the lane queue appends to a line's brief when its lane ended; the digest ignores it.
END_MARK = "Previous end of this lane"
_ENDED_PREFIX = "ended-"
# The holder prefix of a load. A row it left leased, with an end that passed and no start mark, was never taken.
LOADER_PREFIX = "queue-load-"
# The declared rank occupies a whole line of the work document.
_PRIORITY = re.compile(
    r"^[ \t]*priority:[ \t]*P(0|[1-9][0-9]*)[ \t]*$", re.MULTILINE | re.IGNORECASE
)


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


class ModelJobRead(NamedTuple):
    """One job's four rows as one read saw them: the lease row, the text, the list and the load time."""

    keys: tuple[str, str, str, str]
    reads: Mapping[str, ModelStateRead]
    row: dict[str, Any] | None
    text: str | None
    listed: str | None


class HandlerFloorFillWorkQueue:
    """Queue and lease operations over the shared conditional store; the store holds the queue's state."""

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

    def _index(self) -> tuple[list[str], int]:
        read = self._store.load(INDEX_KEY)
        items = json.loads(read.payload) if read.payload else []
        return [str(i) for i in items], read.version

    def _lease_row(self, item: str) -> tuple[dict[str, Any] | None, int]:
        read = self._store.load(LEASE_PREFIX + item)
        row = json.loads(read.payload) if read.payload else None
        # An empty row is what a load of a key with no row writes: it reads as no row.
        return row or None, read.version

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
        """Open keys in rank order, oldest first within a rank, using an existing row snapshot when supplied."""
        return tuple(self.pending_ranks(rows))

    def pending_ranks(
        self, rows: Mapping[str, Mapping[str, Any]] | None = None
    ) -> dict[str, int | None]:
        """Read the open documents once. The index still records the original age of a reopened key."""
        read = self.rows() if rows is None else rows
        waiting = tuple(item for item, row in read.items() if not self._is_closed(row))
        return self.handle(ModelFloorFillPendingRequest(items=waiting)).ranks

    def handle(self, request: ModelFloorFillPendingRequest) -> ModelFloorFillPending:
        """Rank one snapshot in a single bulk read, keeping queue order for ties."""
        documents = self._payloads(DOCUMENT_PREFIX, request.items)
        ranks = {
            item: self._rank(json.loads(documents[item])) if item in documents else None
            for item in request.items
        }
        return ModelFloorFillPending(
            ranks=dict(
                sorted(ranks.items(), key=lambda pair: (pair[1] is None, pair[1]))
            )
        )

    @staticmethod
    def _rank(document: str) -> int | None:
        """Ignore quoted history, including priority lines from a previous ending."""
        base = (
            document.replace("\\n", "\n")
            .replace("\t", "\n")
            .partition("\n\n" + END_MARK)[0]
        )
        return min((int(rank) for rank in _PRIORITY.findall(base)), default=None)

    def is_p0(self, item: str) -> bool:
        """Whether the item's document declares the P0 mark."""
        return self._rank(self.document(item) or "") == 0

    def document(self, item: str) -> str | None:
        """The item's work, or None when it carries none."""
        payload = self._store.load(DOCUMENT_PREFIX + item).payload
        return None if payload is None else str(json.loads(payload))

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

    def attempts(self) -> range:
        """How often a write that lost to another writer is read and tried again."""
        return range(_MAX_ATTEMPTS)

    def read_job(self, item: str, list_item: str, loaded_item: str) -> ModelJobRead:
        """The job's four rows in one read; ``list_item`` and ``loaded_item`` name the list and load-time documents."""
        keys = (
            LEASE_PREFIX + item,
            DOCUMENT_PREFIX + item,
            DOCUMENT_PREFIX + list_item,
            DOCUMENT_PREFIX + loaded_item,
        )
        if isinstance(self._store, ProtocolFloorStateBulkReader):
            found = self._store.load_many(keys)
        else:
            found = {key: self._store.load(key) for key in keys}
        absent = ModelStateRead(payload=None, version=0)
        reads = {key: found.get(key, absent) for key in keys}
        row, text, listed = (
            None if (payload := reads[key].payload) is None else json.loads(payload)
            for key in keys[:3]
        )
        return ModelJobRead(keys, reads, row or None, text, listed)

    def load_holder(self, row: Mapping[str, Any] | None) -> str | None:
        """Who holds ``row`` with an end that has not passed, else None; a load leaves such a job as it is."""
        until = (row or {}).get("expires_at")
        if not row or not until or datetime.fromisoformat(str(until)) <= self._now():
            return None
        return str(row.get("holder"))

    def load_job(
        self,
        item: str,
        read: ModelJobRead,
        text: str,
        listed: str,
        loaded_at: str,
        hold: Mapping[str, str] | None,
    ) -> bool:
        """Store the whole job in one write over ``read``; False, with nothing written, when any row changed since."""
        return self._write_job(
            read,
            self._row_after_load(read.row, hold, new=read.text is None),
            text,
            listed,
            loaded_at,
        )

    def takes_hold(self, read: ModelJobRead, hold: Mapping[str, str]) -> bool:
        """Whether a held load of the job read leaves it held, or it is a refused one, which nothing places."""
        row = self._row_after_load(read.row, hold, new=read.text is None)
        return row.get("state") in (STATE_HELD, STATE_REFUSED)

    def refuse_job(
        self, read: ModelJobRead, placer: str, reason: str, listed: str
    ) -> bool:
        """End a claimed job ``refused`` and keep ``listed`` as its list, in one write over ``read``.

        A line that was placed counts one host_state_ends and keeps its start time. A closed line that was not
        placed, and one that waits out a delay, keep their row. False when any row changed since the read."""
        loaded = read.reads[read.keys[3]].payload
        return self._write_job(
            read,
            self._row_refused(read, placer, reason),
            read.text or "",
            listed,
            "" if loaded is None else str(json.loads(loaded)),
        )

    def _write_job(
        self,
        read: ModelJobRead,
        row: Mapping[str, Any],
        text: str,
        listed: str,
        loaded_at: str,
    ) -> bool:
        if not isinstance(self._store, ProtocolFloorStateGroupWriter):
            raise TypeError("queue-store-writes-no-group")
        payloads = (
            json.dumps(dict(row)),
            json.dumps(text),
            json.dumps(listed),
            json.dumps(loaded_at),
        )
        return self._store.compare_and_set_many(
            tuple(
                ModelStateChange(
                    key=key,
                    expected_version=read.reads[key].version,
                    new_version=read.reads[key].version + 1,
                    payload=payload,
                )
                for key, payload in zip(read.keys, payloads, strict=True)
            )
        )

    def _row_after_load(
        self,
        row: Mapping[str, Any] | None,
        hold: Mapping[str, str] | None,
        *,
        new: bool,
    ) -> Mapping[str, Any]:
        """The lease row a loaded job is left with. An ended lease of a loader that never started it is no lease.

        A held load holds a job that is held, released or delayed and was never sent. A job whose work was missing
        (``new``) is stored as new, so a held load holds it."""
        left = (
            row is not None
            and row.get("state") == STATE_LEASED
            and str(row.get("holder")).startswith(LOADER_PREFIX)
            and "expires_at" in row
            and datetime.fromisoformat(str(row["expires_at"])) <= self._now()
            and "started_at" not in row
        )
        fresh = row is None or left
        kept = (
            {k: v for k, v in row.items() if k not in ("holder", "state", "expires_at")}
            if row is not None and left
            else {}
        )
        state = (row or {}).get("state")
        queued = state == STATE_HELD or (
            state == STATE_RELEASED and "started_at" not in (row or {})
        )
        if hold is not None and (fresh or new or queued):
            return {**_history(row), **hold}
        if fresh:
            return {**kept, "state": STATE_RELEASED} if kept else {}
        return row or {}

    def _row_refused(
        self, read: ModelJobRead, placer: str, reason: str
    ) -> Mapping[str, Any]:
        row = read.row or {}
        if row.get("state") == STATE_DONE:
            kept: dict[str, Any] = {
                "attempts": int(row.get("attempts", 0)),
                "restarts": int(row.get("restarts", 0)),
                "host_state_ends": int(row.get("host_state_ends", 0)) + 1,
                **({"started_at": row["started_at"]} if "started_at" in row else {}),
            }
        else:
            until = row.get("expires_at") or row.get("not_before")
            waiting = until and datetime.fromisoformat(str(until)) > self._now()
            if self._is_closed(row) or waiting:
                return row
            kept = _carried(row)
        return {
            **kept,
            "holder": placer,
            "state": STATE_REFUSED,
            "reason": reason,
            "document": _digest_of(read.text),
        }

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

    def insert_documents(self, documents: Mapping[str, str]) -> tuple[str, ...]:
        """Load keys with their work, never over work already stored; answers the keys this call wrote.

        Each document is one insert-if-absent write, so a line another writer stored, and a placer claimed, since the
        caller chose its keys keeps its text. Every key is listed, so a load that stopped half way is still completed."""
        written = tuple(
            item
            for item, text in documents.items()
            if self._store.compare_and_set(
                DOCUMENT_PREFIX + item, 0, 1, json.dumps(text)
            )
        )
        self.enqueue(documents)
        return written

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

        A held key is given back with the delay and the counts of tries its row kept through the hold. A refused key resent with its document unchanged keeps its attempts and restarts; an edited one starts fresh.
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
                if row.get("state") == STATE_HELD:
                    kept = _history(row)
                else:
                    kept = _carried(row) if same and "document" in row else {}
                changed += self._write(item, version, {**kept, "state": STATE_RELEASED})
        return changed

    def lease(self, item: str, placer: str) -> bool:
        """Take the one lease of ``item`` for ``placer``; False when another holds it live, it waits or it is closed."""
        row, version = self._lease_row(item)
        now = self._now()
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

    def mark_started(self, item: str, placer: str) -> bool:
        """Record that ``placer`` is about to send ``item``; False when it lost the lease or a send was attempted."""
        row, version = self._mine(item, placer)
        if row is None or row.get("started_at"):
            return False
        now = self._now().astimezone(UTC).isoformat()
        return self._write(
            item, version, {**row, "started_at": now, "expires_at": self._lapses_at()}
        )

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
        unstarted_only: bool = False,
    ) -> bool:
        """Put ``item`` back on the queue with its reason, placeable after the delay; ``counted`` adds an attempt."""
        row, version = self._mine(item, placer)
        # A replan may give back a reservation only while the same lease is still unstarted.
        if row is None or (unstarted_only and row.get("started_at")):
            return False
        not_before = self._now() + timedelta(seconds=delay_seconds)
        kept = {k: v for k, v in _carried(row).items() if k != "started_at"}
        return self._write(
            item,
            version,
            {
                **kept,
                "attempts": int(row.get("attempts", 0)) + (1 if counted else 0),
                "state": STATE_RELEASED,
                "reason": reason,
                "not_before": not_before.astimezone(UTC).isoformat(),
            },
        )

    def refuse(self, item: str, placer: str, reason: str) -> bool:
        """End ``item`` unplaced, with its reason; it is never leased again."""
        return self._close(
            item, placer, STATE_REFUSED, reason=reason, document=self._digest(item)
        )

    def retire(self, item: str, placer: str, reason: str) -> bool:
        """End a waiting, held, delayed or refused ``item`` with ``reason``, without leasing it first.

        ``lease`` rejects a held line and one waiting out a delay, so this is one conditional write on the row read:
        False when a placer holds it live, it is done, or the row changed since the read."""
        row, version = self._lease_row(item)
        if row is not None and (
            row.get("state") == STATE_DONE or self.live_holder(row) is not None
        ):
            return False
        return self._write(
            item,
            version,
            {
                **_carried(row),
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
        self, item: str, reason: str, *, counted: bool = True, keep_start: bool = False
    ) -> bool:
        """Put a placed ``item`` back on the queue: its lane never started. Adds one to its restarts, or, when
        ``counted`` is false (the host refused the start), one to its host_state_ends instead. ``keep_start`` keeps the
        send's start time, for a job that did claim."""
        row, version = self._lease_row(item)
        if row is None or row.get("state") != STATE_DONE:
            return False
        return self._write(
            item,
            version,
            {
                "attempts": int(row.get("attempts", 0)),
                "restarts": int(row.get("restarts", 0)) + (1 if counted else 0),
                "host_state_ends": int(row.get("host_state_ends", 0))
                + (0 if counted else 1),
                "state": STATE_RELEASED,
                "reason": reason,
                **(
                    {"started_at": row["started_at"]}
                    if keep_start and "started_at" in row
                    else {}
                ),
            },
        )

    def _close(self, item: str, placer: str, state: str, **extra: str | None) -> bool:
        row, version = self._mine(item, placer)
        if row is None:
            return False
        return self._write(
            item,
            version,
            {**_carried(row), "holder": placer, "state": state, **extra},
        )

    def _lapses_at(self) -> str:
        return (
            (self._now() + timedelta(seconds=self._ttl_seconds))
            .astimezone(UTC)
            .isoformat()
        )

    def _digest(self, item: str) -> str:
        return _digest_of(self.document(item))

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


def _digest_of(text: str | None) -> str:
    base = (text or "").partition("\n\n" + END_MARK)[0]
    return hashlib.sha256(base.encode()).hexdigest()


def _carried(row: Mapping[str, Any] | None) -> dict[str, Any]:
    return {key: row[key] for key in _CARRIED if row and key in row}


def _history(row: Mapping[str, Any] | None) -> dict[str, Any]:
    """What a hold keeps of the job under it and ``activate`` gives back: the delay it waits out and its tries."""
    delay = {"not_before": row["not_before"]} if row and "not_before" in row else {}
    return {**_carried(row), **delay}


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
    "LOADER_PREFIX",
    "HandlerFloorFillWorkQueue",
    "HoldError",
    "ModelJobRead",
    "NotBeforeError",
    "lease_next",
]
