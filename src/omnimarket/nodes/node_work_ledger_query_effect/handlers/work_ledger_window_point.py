# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The answers of the two window point queries (OMN-27896).

``window-digest`` is the digest the ledger-catchup skill's catchup.sh prints, computed here from the store's
non-STATUS rows of the window (the STATUS rows are only counted), so the reader prints a few dozen lines
instead of folding every row of the window. ``repo-rows`` is what pause_check.sh reads: the window's HOLD,
REVIEW_HOLD and RELEASE rows and the rows naming one repository, plus every hold still in force from before the
window with the releases that name it, oldest first, each once. All are read with the store's narrowing, so the
query node never loads the whole window for them.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from omnimarket.models.work_ledger_query import ModelWorkLedgerRowRecord
from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
    work_ledger_query_replay as replay,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_state_answer import (
    partition_stale_holds,
)

#: The row types catchup's digest lists or folds; STATUS rows are only counted.
DIGEST_KINDS = (
    "CLAIM",
    "TERMINAL",
    "CLOSEOUT",
    "HOLD",
    "HELD",
    "RELEASE",
    "RULING",
    "OPERATOR-CONSENT",
    "MSG",
    "ACK",
    "CORRECTION",
    "FRICTION",
)
#: The row types pause_check reads whatever they name.
PAUSE_KINDS = ("HOLD", "REVIEW_HOLD", "RELEASE")
#: The row types read over the whole ledger to find the holds still in force, whatever their age.
HOLD_HISTORY_KINDS = ("HELD", *PAUSE_KINDS)
_PAUSE_HOLD_TYPES = frozenset(HOLD_HISTORY_KINDS) - {"RELEASE"}
#: Rows a digest section prints when the request names no limit (catchup's CATCHUP_CAP default).
DEFAULT_DIGEST_CAP = 6
_SHORT = 150


def _ordered(
    rows: Iterable[ModelWorkLedgerRowRecord],
) -> list[ModelWorkLedgerRowRecord]:
    unique = {r.row_id: r for r in rows}
    return sorted(unique.values(), key=lambda r: (r.row_ts, r.row_id))


def standing_holds(
    history: Sequence[ModelWorkLedgerRowRecord],
    *,
    now: datetime,
    stale_after: timedelta,
) -> tuple[ModelWorkLedgerRowRecord, ...]:
    """The hold rows of ``history`` still in force at ``now`` and the RELEASE rows that name one.

    In force is what the ``holds`` query means by it: an id, not released whole, no passed ``until=``
    and not stale. A RELEASE scoped to some PRs leaves the hold in force and is returned with it, so
    the reader frees those PRs and no others.
    """
    rows = replay.parse_rows(history)
    holds, _ = replay.holds_in_force(rows, now=now, types=_PAUSE_HOLD_TYPES)
    live, _ = partition_stale_holds(holds, now, stale_after)
    standing = {h.hold_id: h.row for h in live if not replay.hold_expired(h.until, now)}
    releases = [
        row.record
        for row in rows
        if row.row_type == "RELEASE" and row.token("re") in standing
    ]
    return (*standing.values(), *releases)


def repo_rows(
    pause_rows: Sequence[ModelWorkLedgerRowRecord],
    named_rows: Sequence[ModelWorkLedgerRowRecord],
    repo: str,
) -> tuple[ModelWorkLedgerRowRecord, ...]:
    """The pause rows and the rows whose first line names ``repo`` (ignoring case), oldest first by
    (row_ts, row_id), each once. The order is the rows keyset a page cursor cuts."""
    wanted = repo.casefold()
    named = [r for r in named_rows if wanted in r.text.casefold()]
    return tuple(_ordered([*pause_rows, *named]))


def _cells(text: str) -> list[str]:
    return [c.strip() for c in text.split(" | ")[2:]]


def _cell(text: str, key: str) -> str:
    """The first word of the cell that starts with ``key=`` (a cell boundary, never a substring)."""
    for part in _cells(text):
        if part.startswith(key + "="):
            value = part[len(key) + 1 :].split()
            return value[0] if value else ""
    return ""


def _cell_all(text: str, key: str) -> str:
    for part in _cells(text):
        if part.startswith(key + "="):
            return part[len(key) + 1 :].strip()
    return ""


def _short(text: str) -> str:
    return text[:_SHORT]


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _names(value: str) -> set[str]:
    return {
        part.rsplit("/", 1)[-1]
        for part in value.replace(",", " ").split()
        if part.rsplit("/", 1)[-1]
    }


class _Holds:
    """catchup's hold fold: a RELEASE with a pr= cell lifts a repo- or PR-scoped hold for those PRs only (OMN-20956)."""

    def __init__(self) -> None:
        self.rows: dict[str, ModelWorkLedgerRowRecord] = {}
        self.prs: dict[str, str] = {}
        self.scoped: dict[str, bool] = {}
        self.released: set[str] = set()
        self.partial: dict[str, set[str]] = {}

    def hold(self, hold_id: str, row: ModelWorkLedgerRowRecord) -> None:
        text = row.text
        self.rows[hold_id] = row
        self.prs[hold_id] = _cell_all(text, "pr")
        self.scoped[hold_id] = bool(
            self.prs[hold_id] or _cell_all(text, "repo") or _cell_all(text, "repos")
        ) and not _cell_all(text, "surface")

    def release(self, hold_id: str, text: str) -> None:
        prs = _cell_all(text, "pr")
        if not prs:
            self.released.add(hold_id)
            return
        self.partial.setdefault(hold_id, set()).update(_names(prs))

    def in_force(self, hold_id: str) -> bool:
        if hold_id in self.released:
            return False
        if hold_id not in self.partial:
            return True
        if not self.scoped.get(hold_id):
            return False
        held = _names(self.prs.get(hold_id, ""))
        return not held or not held <= self.partial[hold_id]


def _emit(rows: Sequence[str], cap: int) -> list[str]:
    if not rows:
        return ["  (none)"]
    out: list[str] = []
    shown = list(rows)
    if len(shown) > cap:
        out.append(
            f"  ... {len(shown) - cap} older rows in this section not shown "
            "(narrow the window, or read them)"
        )
        shown = shown[-cap:]
    return [*out, *("  " + r for r in shown)]


def digest_lines(
    rows: Sequence[ModelWorkLedgerRowRecord],
    *,
    since: datetime,
    until: datetime,
    status_rows: int | None,
    cap: int,
) -> tuple[str, ...]:
    """catchup.sh's digest of the window [since, until] from its non-STATUS rows, each section capped at ``cap``."""
    window = f"Window: {_stamp(since)} -> {_stamp(until)}"
    ordered = [r for r in _ordered(rows) if since <= r.row_ts <= until]
    if not ordered and not status_rows:
        return (
            f"{window}: no ledger row is stamped at or after T0. Widen the window, "
            "or say so and stop.",
        )
    claims: dict[str, ModelWorkLedgerRowRecord] = {}
    closed: dict[str, int] = {}
    opened: dict[str, int] = {}
    holds = _Holds()
    legacy: list[str] = []
    rulings: list[str] = []
    messages: dict[str, tuple[int, ModelWorkLedgerRowRecord]] = {}
    acked: set[str] = set()
    corrections: list[str] = []
    friction: list[str] = []
    for index, row in enumerate(ordered):
        kind, text = row.row_type, row.text
        if kind == "CLAIM":
            lane = _cell(text, "lane")
            if lane:
                claims[lane], opened[lane] = row, index
        elif kind in ("TERMINAL", "CLOSEOUT"):
            lane = _cell(text, "lane")
            if lane:
                closed[lane] = index
        elif kind in ("HOLD", "HELD"):
            hold_id = _cell(text, "id")
            if hold_id:
                holds.hold(hold_id, row)
            else:
                legacy.append(_short(text))
        elif kind == "RELEASE":
            ref = _cell(text, "re")
            if ref:
                holds.release(ref, text)
        elif kind in ("RULING", "OPERATOR-CONSENT"):
            rulings.append(_short(text))
        elif kind == "MSG":
            msg_id = _cell(text, "id")
            if msg_id:
                messages[msg_id] = (index, row)
        elif kind == "ACK":
            ref = _cell(text, "re")
            if ref:
                acked.add(ref)
        elif kind == "CORRECTION":
            corrections.append(_short(text))
        elif kind == "FRICTION":
            friction.append(_short(text))
    open_claims = [
        f"{_stamp(claims[lane].row_ts)}: {lane}"
        for lane in sorted(claims, key=lambda lane: opened[lane])
        if lane not in closed or closed[lane] < opened[lane]
    ]
    in_force = [
        _short(holds.rows[hold_id].text)
        for hold_id in sorted(holds.rows, key=lambda h: holds.rows[h].row_ts)
        if holds.in_force(hold_id)
    ]
    unanswered = [
        _short(row.text)
        for msg_id, (_, row) in sorted(messages.items(), key=lambda kv: kv[1][0])
        if msg_id not in acked
    ]
    counted = "not counted" if status_rows is None else str(status_rows)
    first = ["  " + _short(ordered[0].text)] if ordered else ["  (only STATUS rows)"]
    return (
        f"{window}. The first non-STATUS row stamped at or after T0:",
        *first,
        "1. Open CLAIMs in the window (no later TERMINAL or CLOSEOUT for the lane): "
        f"{len(open_claims)}",
        *_emit(open_claims, cap),
        f"2. HOLD rows in force (no RELEASE re=<id>): {len(in_force)}",
        *_emit(in_force, cap),
        "   Legacy HOLD/HELD rows with no id= (PR verdicts, awareness only): "
        f"{len(legacy)}",
        *_emit(legacy, cap),
        f"3. RULING and OPERATOR-CONSENT rows: {len(rulings)}",
        *_emit(rulings, cap),
        f"4. Unanswered MSG rows (no ACK re=<id>): {len(unanswered)}",
        *_emit(unanswered, cap),
        f"5. CORRECTION rows: {len(corrections)}   (STATUS rows in the window: {counted}, "
        "not listed)",
        *_emit(corrections, cap),
        f"6. FRICTION rows: {len(friction)}",
        *_emit(friction, cap),
    )


__all__ = [
    "DEFAULT_DIGEST_CAP",
    "DIGEST_KINDS",
    "HOLD_HISTORY_KINDS",
    "PAUSE_KINDS",
    "digest_lines",
    "repo_rows",
    "standing_holds",
]
