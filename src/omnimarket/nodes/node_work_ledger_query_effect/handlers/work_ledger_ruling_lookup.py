# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Direct ruling lookups: the rulings since a lane's CLAIM, and the ruling at one key (OMN-18645).

The publish guard (omniclaude, OMN-18645) asks one question before a lane may push: has a RULING
landed since this lane's newest CLAIM that the lane has not acknowledged? It used to ask the node
for every CLAIM, RULING and ACK row of a 30 day window and parse each row's text, which measured
263.3 s over 61,565 rows (OMN-26330) against the guard's 150 s bound. This module answers the same
facts by lookup:

* the lane's newest CLAIM from ``work_ledger_latest`` by its primary key ``(subject_kind, subject,
  row_type)``, joined to its row by ``row_id``;
* the RULING rows, and the lane's own ACK rows, stamped at or after the start, from
  ``work_ledger_rows`` by its ``row_ts`` index (the start is the CLAIM's stamp, or an earlier
  ``since`` the caller names for observations it still owes an ACK);
* the ruling at one key (its stamp, optionally its lane) from the same ``row_ts`` index.

No row is parsed to decide whether it is kept: the store selects by row type, lane and stamp.
Before it reads, the lookup confirms the table and the indexes it depends on exist; when one is
missing it raises :class:`WorkLedgerMissingStateError` and the node answers a typed refusal,
never an empty page and never a window read in its place.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, NamedTuple, Protocol, runtime_checkable

from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    WorkLedgerReadError,
)

#: The query the direct lookups ride on: ``open-rulings`` with a lane or a row_ref, not a ticket.
RULING_LOOKUP_FORMS = ("lane", "row_ref")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_ROW_REF = re.compile(
    r"^(?P<stamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)(?::(?P<lane>[A-Za-z0-9][A-Za-z0-9_.:-]*))?$"
)


class WorkLedgerMissingStateError(WorkLedgerReadError):
    """A table or index the direct lookup reads is not there; nothing was read."""

    def __init__(self, missing: Sequence[str]) -> None:
        self.missing = tuple(missing)
        super().__init__(
            "missing_state: " + ", ".join(self.missing) + " not found; a direct ruling "
            "lookup does not fall back to reading a window of rows"
        )


class RulingLookup(NamedTuple):
    """One direct lookup's rows and the watermark of the table it was read at."""

    claim: ModelWorkLedgerRowRecord | None
    rows: tuple[ModelWorkLedgerRowRecord, ...]
    watermark: datetime | None


#: The indexes the lookups read by, as migrations 0000 and 0011 of node_projection_work_ledger name them.
ROWS_TS_INDEX = "idx_work_ledger_rows_ts"
LATEST_KEY_INDEX = "work_ledger_latest_pkey"
LATEST_AT_INDEX = "work_ledger_latest_at_idx"

_ROW_COLUMNS = (
    "r.row_id, r.row_ts, r.row_type, r.row_lane, r.raw_row, r.source, r.projected_at"
)
_PRESENT_SQL = (
    "SELECT name, to_regclass(name) IS NOT NULL FROM unnest(%s::text[]) AS name"
)
# The watermark is the newest stamp the projection wrote into the latest table, read by its ``at``
# index: max(projected_at) of that table has no index and read every entry (423 ms on dev).
_WATERMARK_SQL = "SELECT max(at) FROM {latest}"
_CLAIM_SQL = (
    f"SELECT {_ROW_COLUMNS} FROM {{latest}} l JOIN {{relation}} r ON r.row_id = l.row_id "
    "WHERE l.subject_kind = 'lane' AND l.subject = %s AND l.row_type = 'CLAIM'"
)
_SINCE_SQL = (
    f"SELECT {_ROW_COLUMNS} FROM {{relation}} r WHERE r.row_ts >= %s AND "
    "(r.row_type = 'RULING' OR (r.row_type = 'ACK' AND r.row_lane = %s)) "
    "ORDER BY r.row_ts, r.row_id"
)
_AT_SQL = (
    f"SELECT {_ROW_COLUMNS} FROM {{relation}} r WHERE r.row_ts = %s AND r.row_type = 'RULING' "
    "AND (%s::text IS NULL OR r.row_lane = %s) ORDER BY r.row_id"
)

Query = Callable[[str, tuple[object, ...]], list[tuple[Any, ...]]]


def _record(row: tuple[Any, ...]) -> ModelWorkLedgerRowRecord:
    row_id, row_ts, row_type, row_lane, raw_row, source, projected_at = row
    return ModelWorkLedgerRowRecord(
        row_id=row_id,
        row_ts=row_ts,
        row_type=row_type,
        row_lane=row_lane,
        text=raw_row.split("\n", 1)[0],
        raw_row=raw_row,
        source=source,
        projected_at=projected_at,
    )


def required_names(relation: str, latest_relation: str | None) -> tuple[str, ...]:
    """Every relation and index the lookups read, schema-qualified."""
    if latest_relation is None:
        raise WorkLedgerMissingStateError(
            ("work_ledger_query.ledger_source.latest_relation (not declared)",)
        )
    rows_schema = relation.split(".", 1)[0]
    latest_schema = latest_relation.split(".", 1)[0]
    return (
        relation,
        latest_relation,
        f"{rows_schema}.{ROWS_TS_INDEX}",
        f"{latest_schema}.{LATEST_KEY_INDEX}",
        f"{latest_schema}.{LATEST_AT_INDEX}",
    )


def confirm_present(query: Query, names: Sequence[str]) -> None:
    """Raise :class:`WorkLedgerMissingStateError` naming each relation or index that is not there."""
    found = {
        str(name): bool(present)
        for name, present in query(_PRESENT_SQL, (list(names),))
    }
    missing = [name for name in names if not found.get(name, False)]
    if missing:
        raise WorkLedgerMissingStateError(missing)


def postgres_rulings_since(
    query: Query, names: Sequence[str], *, lane: str, since: datetime | None
) -> RulingLookup:
    """The lane's newest CLAIM, then the RULING rows and the lane's ACK rows from the start on."""
    confirm_present(query, names)
    claims = [_record(row) for row in query(_CLAIM_SQL, (lane,))]
    claim = claims[0] if claims else None
    starts = [moment for moment in (since, claim.row_ts if claim else None) if moment]
    rows: tuple[ModelWorkLedgerRowRecord, ...] = ()
    if starts:
        rows = tuple(_record(row) for row in query(_SINCE_SQL, (min(starts), lane)))
    marks = query(_WATERMARK_SQL, ())
    return RulingLookup(claim, rows, marks[0][0] if marks else None)


def postgres_ruling_at(
    query: Query, names: Sequence[str], *, at: datetime, lane: str | None
) -> RulingLookup:
    """The RULING rows stamped exactly ``at`` (of ``lane`` when one is named)."""
    confirm_present(query, names)
    rows = tuple(_record(row) for row in query(_AT_SQL, (at, lane, lane)))
    marks = query(_WATERMARK_SQL, ())
    return RulingLookup(None, rows, marks[0][0] if marks else None)


@runtime_checkable
class ProtocolWorkLedgerRulingReader(Protocol):
    """The two direct ruling lookups (OMN-18645)."""

    def read_rulings_since(
        self, *, lane: str, since: datetime | None
    ) -> RulingLookup: ...

    def read_ruling_at(self, *, at: datetime, lane: str | None) -> RulingLookup: ...


def is_ruling_lookup(request: ModelWorkLedgerQueryRequest) -> bool:
    """An ``open-rulings`` request naming a lane or a row_ref, not a ticket."""
    return request.ticket is None and (
        request.lane is not None or request.row_ref is not None
    )


def parse_row_ref(row_ref: str) -> tuple[datetime, str | None]:
    """A ruling key: its stamp, or its stamp and lane (``<stamp>:<lane>``)."""
    found = _ROW_REF.match(row_ref)
    if found is None:
        raise WorkLedgerReadError(
            f"row_ref {row_ref!r} is not a ruling key (<stamp> or <stamp>:<lane>)"
        )
    at = datetime.strptime(found["stamp"], _STAMP).replace(tzinfo=UTC)
    return at, found["lane"]


def lookup(
    reader: ProtocolWorkLedgerRulingReader, request: ModelWorkLedgerQueryRequest
) -> RulingLookup:
    """Run the lookup the request names."""
    if request.row_ref is not None:
        at, lane = parse_row_ref(request.row_ref)
        return reader.read_ruling_at(at=at, lane=lane)
    assert request.lane is not None
    return reader.read_rulings_since(lane=request.lane, since=request.since)


def lookup_answer(
    request: ModelWorkLedgerQueryRequest, found: RulingLookup
) -> dict[str, object]:
    """The answer's lines: a summary line, the CLAIM, then the rows oldest first.

    A line is the row's first line, the line a rows read prints, so a caller that hashes a
    RULING line hashes the same text it hashed when it read rows.
    """
    rows = ((found.claim,) if found.claim is not None else ()) + found.rows
    if request.row_ref is not None:
        head = f"RULING-AT key={request.row_ref} n={len(found.rows)}"
    else:
        claim = (
            found.claim.row_ts.astimezone(UTC).strftime(_STAMP)
            if found.claim is not None
            else "none"
        )
        head = (
            f"RULINGS-SINCE lane={request.lane} claim={claim} "
            f"rulings={sum(r.row_type == 'RULING' for r in found.rows)} "
            f"acks={sum(r.row_type == 'ACK' for r in found.rows)}"
        )
    # Lines only: the typed rows would double the answer, and the answer bound refuses past it.
    return {
        "matched": len(rows),
        "page_size": len(rows),
        "lines": (head, *(r.text for r in rows)),
    }


__all__ = [
    "LATEST_AT_INDEX",
    "LATEST_KEY_INDEX",
    "ROWS_TS_INDEX",
    "RULING_LOOKUP_FORMS",
    "ProtocolWorkLedgerRulingReader",
    "RulingLookup",
    "WorkLedgerMissingStateError",
    "is_ruling_lookup",
    "lookup",
    "lookup_answer",
    "parse_row_ref",
    "postgres_ruling_at",
    "postgres_rulings_since",
    "required_names",
]
