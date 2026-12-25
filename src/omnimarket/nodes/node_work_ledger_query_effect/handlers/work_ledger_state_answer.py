# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render a page of ``work_ledger_state`` as the answer of a point query (OMN-21948).

The state table selects the open set; each entity's opening row is rendered with
the markdown ledger's own read rules (``work_ledger_query_replay``) so the typed
sections and the ``lines`` match what the ``onex-ledger`` verbs print. Where the
file prints ``L<n>``, a position that does not exist in the log, the line ends
with ``db:<row_id>`` instead.

A page that cannot be rendered whole (an opening row that is not a ledger row, a
hold the rules drop) is a read error, never a shorter page.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerHoldCounts,
    ModelWorkLedgerHoldInForce,
    ModelWorkLedgerInboxEntry,
    ModelWorkLedgerOpenClaim,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerStateCursor,
    ModelWorkLedgerStateEntity,
    ModelWorkLedgerStatePage,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
    work_ledger_query_replay as replay,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_contract import (
    read_contract,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    WorkLedgerReadError,
)

_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_FREE_TEXT_WIDTH = 160


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_STAMP_FORMAT)


def parse_claims_since(value: str) -> datetime:
    try:
        return datetime.strptime(value, _STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        raise WorkLedgerReadError(
            f"claims_since {value!r} is not a ledger timestamp"
        ) from None


def encode_cursor(
    point: EnumWorkLedgerQueryKind, entity: ModelWorkLedgerStateEntity
) -> str:
    """Opaque cursor naming the last entity of a page and the query it belongs to."""
    body = json.dumps(
        {"q": point.value, "o": entity.opened_at.isoformat(), "k": entity.entity_key},
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")


def decode_cursor(
    cursor: str, point: EnumWorkLedgerQueryKind
) -> ModelWorkLedgerStateCursor:
    try:
        body = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if body["q"] != point.value:
            raise WorkLedgerReadError(f"cursor belongs to query {body['q']!r}")
        return ModelWorkLedgerStateCursor(
            opened_at=datetime.fromisoformat(body["o"]), entity_key=body["k"]
        )
    except WorkLedgerReadError:
        raise
    except (binascii.Error, ValueError, KeyError, TypeError, ValidationError):
        raise WorkLedgerReadError("cursor is not a page cursor of this query") from None


def _parsed(entities: Sequence[ModelWorkLedgerStateEntity]) -> list[replay.LedgerRow]:
    """One ledger row per entity, in order; an entity whose row does not parse is an error."""
    rows = replay.parse_rows(e.opened_row for e in entities)
    if len(rows) != len(entities):
        known = {r.record.row_id for r in rows}
        lost = next(e for e in entities if e.opened_row.row_id not in known)
        raise WorkLedgerReadError(
            f"state entity {lost.entity_key}: opening row {lost.opened_row.row_id} "
            "is not a ledger row"
        )
    return rows


def load_hold_stale_after(contract_path: Path) -> timedelta:
    """The age past which an ``until=open`` HOLD with no RELEASE is stale, not in force
    (cutover plan section 13, answer 2: "A hold order, then 14 days counts as stale")."""
    contract = read_contract(contract_path)
    section = contract.get("work_ledger_query") if isinstance(contract, dict) else None
    days = section.get("hold_stale_after_days") if isinstance(section, dict) else None
    if not isinstance(days, int) or isinstance(days, bool) or days < 1:
        raise ValueError(
            "work_ledger_query.hold_stale_after_days must be a positive integer"
        )
    return timedelta(days=days)


def stale_hold(
    until: str | None, opened: datetime, now: datetime, stale_after: timedelta
) -> bool:
    """An open-ended hold older than the bound; a hold with an end stamp expires on its own."""
    return (until is None or until in {"", "open"}) and now - opened > stale_after


def _stale_heading(count: int, stale_after: timedelta) -> str:
    return (
        f"HOLD stale={count}: until=open, no RELEASE, older than {stale_after.days}d; "
        "not in force"
    )


def _age(now: datetime, moment: datetime) -> str:
    seconds = max(0, int((now - moment).total_seconds()))
    return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"


def partition_stale_holds(
    holds: Sequence[ModelWorkLedgerHoldInForce], now: datetime, stale_after: timedelta
) -> tuple[list[ModelWorkLedgerHoldInForce], list[ModelWorkLedgerHoldInForce]]:
    """Split holds into (live, stale) in one pass, with no pairwise model comparison."""
    live: list[ModelWorkLedgerHoldInForce] = []
    stale: list[ModelWorkLedgerHoldInForce] = []
    for hold in holds:
        # A partly released hold (a scoped RELEASE freed some of its PRs) still stands.
        is_stale = not hold.freed and stale_hold(
            hold.until, hold.row.row_ts, now, stale_after
        )
        (stale if is_stale else live).append(hold)
    return live, stale


def hold_lines(
    holds: Sequence[ModelWorkLedgerHoldInForce],
    stale: Sequence[ModelWorkLedgerHoldInForce],
    counts: ModelWorkLedgerHoldCounts,
    now: datetime,
    stale_after: timedelta,
) -> tuple[str, ...]:
    """The ``holds`` verb lines: live holds, then the stale ones with their age."""
    lines = [
        f"HOLD {h.hold_id} by={h.by} scope=<"
        + ";".join(
            f"{key}={value}"
            for key, value in (
                ("to", h.to),
                ("repo", h.repo),
                ("pr", h.pr),
                ("surface", h.surface),
            )
            if value
        )
        + f"> until={h.until or 'open'} db:{h.row.row_id}"
        for h in holds
    ] or [
        f"HOLD none checked={counts.checked} released={counts.released} "
        f"expired={counts.expired} legacy-no-id={counts.legacy_no_id}"
    ]
    if stale:
        lines.append(_stale_heading(len(stale), stale_after))
        lines += [
            f"  STALE {h.hold_id} by={h.by} age={_age(now, h.row.row_ts)} db:{h.row.row_id}"
            for h in stale
        ]
    return tuple(lines)


def _hold_lines(
    request: ModelWorkLedgerQueryRequest,
    entities: Sequence[ModelWorkLedgerStateEntity],
    page: ModelWorkLedgerStatePage,
    now: datetime,
    stale_after: timedelta,
) -> dict[str, object]:
    rows = _parsed(entities)
    open_holds, _ = replay.holds_in_force(rows, now=now)
    if len(open_holds) != len(entities):
        raise WorkLedgerReadError(
            f"state page holds {len(entities)} open holds but {len(open_holds)} read as in force"
        )
    holds, stale = partition_stale_holds(open_holds, now, stale_after)
    counts = ModelWorkLedgerHoldCounts(
        checked=page.total, released=page.released, expired=page.expired
    )
    return {
        "matched": len(holds),
        "holds": tuple(holds),
        "hold_counts": counts,
        "lines": hold_lines(holds, stale, counts, now, stale_after),
    }


def _free_text(row: replay.LedgerRow) -> str:
    free = [c for c in row.cells if not replay.FIELD_RE.match(c)]
    return max(free, key=len) if free else ""


def stale_hold_row(
    row: replay.LedgerRow, now: datetime, stale_after: timedelta
) -> bool:
    return row.row_type == "HOLD" and stale_hold(
        row.token("until") or None, row.record.row_ts, now, stale_after
    )


def _promise_mark(entry: ModelWorkLedgerInboxEntry) -> str:
    """`` due=<time> OVERDUE|pending`` or `` conditional <cell>``; nothing for a plain entry."""
    if entry.due:
        return f" due={entry.due} {'OVERDUE' if entry.overdue else 'pending'}"
    return f" conditional {entry.condition}" if entry.condition else ""


def _inbox_line(
    row: replay.LedgerRow, entry: ModelWorkLedgerInboxEntry, mark: str
) -> str:
    """One open inbox entry: the cells the ledger-msg inbox reader prints (OMN-17427), its stamp, its
    sender, its id, the ``receipt`` cell and the promise mark when the row has one, then the free text."""
    receipt = row.token("receipt")
    return (
        f"  {mark}{row.row_type} id={row.token('id')} "
        f"from={row.token('from') or row.token('lane')} at={row.stamp}"
        f"{f' receipt={receipt}' if receipt else ''}{_promise_mark(entry)} "
        f"db:{row.record.row_id}: "
        f"{_free_text(row)[:_FREE_TEXT_WIDTH]}"
    )


def inbox_answer(
    every: Sequence[replay.LedgerRow],
    lanes: Sequence[str],
    now: datetime,
    stale_after: timedelta,
) -> dict[str, object]:
    """The ``inbox`` sections and lines of parsed rows; stale holds are counted out, not hidden."""
    rows = [r for r in every if not stale_hold_row(r, now, stale_after)]
    by_id = {r.record.row_id: r for r in rows}
    boxes = tuple(replay.inbox(rows, lane, now) for lane in lanes)
    lines: list[str] = []
    for box in boxes:
        stale_count = len(replay.inbox(every, box.lane).entries) - len(box.entries)
        opened = [by_id[e.row.row_id] for e in box.entries]
        action = [(by_id[e.row.row_id], e) for e in box.entries if e.needs_action]
        holds = sum(r.row_type == "HOLD" for r, _ in action)
        newest = max((r.stamp for r in opened), default="none")
        lines.append(
            f"inbox {box.lane}: {len(opened)} open, {len(action)} need action "
            f"(HOLD:{holds} ask:{len(action) - holds}), "
            f"{len(opened) - len(action)} FYI, newest={newest}"
        )
        fyi = [(by_id[e.row.row_id], e) for e in box.entries if not e.needs_action]
        lines += [_inbox_line(r, e, "") for r, e in action]
        lines += [_inbox_line(r, e, "FYI ") for r, e in fyi]
        if stale_count:
            lines.append("  " + _stale_heading(stale_count, stale_after))
    return {
        "matched": sum(len(b.entries) for b in boxes),
        "inbox": boxes,
        "lines": tuple(lines),
    }


def _inbox_lines(
    request: ModelWorkLedgerQueryRequest,
    entities: Sequence[ModelWorkLedgerStateEntity],
    now: datetime,
    stale_after: timedelta,
) -> dict[str, object]:
    lanes = request.lanes or ((request.lane,) if request.lane else ())
    return inbox_answer(_parsed(entities), lanes, now, stale_after)


#: The opening CLAIM's cells the duplicate guard matches that the leading cells do not carry (OMN-26387). They ride at the TAIL of
#: the line, each a pipe-separated cell so a value with spaces (``cause=<repo>:<check name>``) stays whole.
_CLAIM_TAIL_CELLS = ("cause", "fix", "adopted")


def _cell_text(row: replay.LedgerRow, key: str) -> str:
    """The whole text of the first cell opening ``key=`` (``cell`` keeps only its first word)."""
    for cell in row.cells:
        if cell.startswith(f"{key}="):
            return cell[len(key) + 1 :].strip()
    return ""


def _claim_lines(
    request: ModelWorkLedgerQueryRequest,
    entities: Sequence[ModelWorkLedgerStateEntity],
    page: ModelWorkLedgerStatePage,
    now: datetime,
) -> dict[str, object]:
    rows = _parsed(entities)
    newest_ledger = stamp(page.ledger_newest) if page.ledger_newest else "none"
    lines = [
        f"open-claims since={request.claims_since or 'beginning'} claims={page.total} "
        f"open={len(entities)} ledger-newest={newest_ledger} now={stamp(now)}"
    ]
    claims: list[ModelWorkLedgerOpenClaim] = []
    for entity, row in zip(entities, rows, strict=True):
        lane = entity.lane or row.cell("lane")
        activity = entity.activity
        newest_ts = activity.newest_row_ts if activity else row.record.row_ts
        newest_kind = activity.newest_row_kind if activity else row.row_type
        rows_since = activity.rows if activity else 1
        leases = list(activity.leases) if activity else []
        if (
            lane.startswith("landing-")
            and len(lane) > len("landing-")
            and lane not in leases
        ):
            leases.append(lane)
        ticket = row.cell("ticket") or row.cell("tickets") or "none"
        pr = row.cell("pr") or "none"
        plan = row.cell("plan") or "none"
        host = row.cell("host") or "none"
        run = row.cell("run") or "none"
        claims.append(
            ModelWorkLedgerOpenClaim(
                lane=lane,
                claim=row.record,
                ticket=ticket,
                pr=pr,
                plan=plan,
                newest_row_stamp=stamp(newest_ts),
                newest_row_kind=newest_kind,
                rows=rows_since,
                host=host,
                run=run,
                leases=tuple(leases),
            )
        )
        lines.append(
            f"OPEN-CLAIM lane={lane} claim={row.stamp} db:{row.record.row_id} "
            f"ticket={ticket} pr={pr} plan={plan} newest-row={stamp(newest_ts)} "
            f"kind={newest_kind} "
            f"age={_age(now, newest_ts)} rows={rows_since} host={host} run={run} "
            f"leases={','.join(leases) or 'none'} liveness=unknown"
            + "".join(
                f" | {key}={value}"
                for key in _CLAIM_TAIL_CELLS
                if (value := _cell_text(row, key))
            )
        )
    return {"matched": len(claims), "open_claims": tuple(claims), "lines": tuple(lines)}


def _ruling_lines(
    request: ModelWorkLedgerQueryRequest,
    entities: Sequence[ModelWorkLedgerStateEntity],
) -> dict[str, object]:
    rows = _parsed(entities)
    stamps = ",".join(r.stamp for r in rows) or "none"
    return {
        "matched": len(rows),
        "rows": tuple(r.record for r in rows),
        "lines": (
            f"OPEN-RULINGS ticket={request.ticket} n={len(rows)} stamps={stamps}",
        ),
    }


#: The answer sections that repeat what the verb lines print, left out of a ``lines_only`` point answer.
_TYPED_SECTIONS = ("holds", "open_claims", "inbox")


def state_answer(
    request: ModelWorkLedgerQueryRequest,
    page: ModelWorkLedgerStatePage,
    now: datetime,
    stale_after: timedelta,
) -> dict[str, object]:
    """The answer sections and verb lines of one state page.

    A ``lines_only`` request gets the verb lines and the counts without the typed sections (``holds``,
    ``open_claims``, ``inbox``), which repeat every entity the lines already print: the page weighs about
    half, so the answer bound holds about twice the entities (OMN-27756).
    """
    kind = request.query
    if kind is EnumWorkLedgerQueryKind.HOLDS:
        answer = _hold_lines(request, page.entities, page, now, stale_after)
    elif kind is EnumWorkLedgerQueryKind.INBOX:
        answer = _inbox_lines(request, page.entities, now, stale_after)
    elif kind is EnumWorkLedgerQueryKind.OPEN_CLAIMS:
        answer = _claim_lines(request, page.entities, page, now)
    else:
        answer = _ruling_lines(request, page.entities)
    if request.lines_only:
        for typed in _TYPED_SECTIONS:
            answer.pop(typed, None)
    return answer


__all__ = [
    "decode_cursor",
    "encode_cursor",
    "hold_lines",
    "inbox_answer",
    "parse_claims_since",
    "partition_stale_holds",
    "state_answer",
]
