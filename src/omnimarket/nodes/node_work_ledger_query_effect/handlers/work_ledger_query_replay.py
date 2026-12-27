# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure replay of database ledger rows with the markdown ledger's read rules.

Each function answers one read the way the markdown ledger's read verbs answer
it (``query``, ``holds``, ``inbox``, ``open-claims``), over records in the
order the database returns them. The rules are copied, not reinterpreted, so a
reader's shadow comparison differs only where the two hold different rows,
which the parity receipts already measure. Two known limits: a markdown reader
sees only rows of the file it opened (the database holds every row the
projection received), and rows stamped in the same second keep file order in
the file but ``(row_ts, projected_at, row_id)`` order here.

Pure: no I/O, no clock (``now`` is passed in).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime

from omnimarket.handlers.work_ledger_text import ledger_order_key
from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerParityStatus,
    EnumWorkLedgerPromiseState,
    ModelWorkLedgerHoldCounts,
    ModelWorkLedgerHoldInForce,
    ModelWorkLedgerInbox,
    ModelWorkLedgerInboxEntry,
    ModelWorkLedgerOpenClaim,
    ModelWorkLedgerParity,
    ModelWorkLedgerParityDay,
    ModelWorkLedgerRowRecord,
)

_STAMP = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
_STAMP_RE = re.compile(rf"^{_STAMP}$")
_ROW_LINE_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ(?: \| |$)")
_ROW_RE = re.compile(
    rf"^(?P<stamp>{_STAMP}) \| (?P<type>[^|]*?)\s*(?:\|(?P<rest>.*))?$"
)
FIELD_RE = re.compile(r"^(?P<key>[A-Za-z][A-Za-z0-9_-]*)=(?P<value>.*)$", re.DOTALL)
_HOLD_TYPES = frozenset({"HOLD", "HELD"})
_CLOSING_TYPES = frozenset({"TERMINAL", "CLOSEOUT"})
RULING_TYPES = ("RULING", "OPERATOR-CONSENT")


class LedgerRow:
    """One row's first line, split as the markdown readers split it.

    A window read holds thousands of rows and most requests keep a few of them, so
    nothing past the row's stamp and type is split until a reader asks for it: the
    cells, the keyed fields and the one-token lookup are each built on first use,
    once, and a row the selection drops on its stamp or type never pays for them.
    """

    __slots__ = (
        "_cells",
        "_fields",
        "_rest",
        "_tokens",
        "record",
        "row_type",
        "stamp",
        "text",
    )

    def __init__(self, record: ModelWorkLedgerRowRecord, match: re.Match[str]) -> None:
        self.record = record
        self.text = record.text
        self.stamp = match.group("stamp")
        self.row_type = match.group("type").strip()
        self._rest: str | None = match.group("rest")
        self._cells: list[str] | None = None
        self._fields: dict[str, list[str]] | None = None
        self._tokens: dict[str, str] | None = None

    @property
    def cells(self) -> list[str]:
        if self._cells is None:
            rest = self._rest
            self._cells = (
                [c.strip() for c in rest.split("|")] if rest is not None else []
            )
        return self._cells

    @property
    def fields(self) -> dict[str, list[str]]:
        if self._fields is None:
            fields: dict[str, list[str]] = {}
            for cell in self.cells:
                keyed = FIELD_RE.match(cell)
                if keyed:
                    fields.setdefault(keyed.group("key").lower(), []).append(
                        keyed.group("value").strip()
                    )
            self._fields = fields
        return self._fields

    def value(self, key: str) -> str | None:
        """The first non-empty value of ``key``."""
        return next((v for v in self.fields.get(key, []) if v), None)

    def token(self, key: str) -> str | None:
        """A value only when its cell is exactly ``key=<one token>``."""
        if self._tokens is None:
            tokens: dict[str, str] = {}
            for cell in self.cells:
                keyed = FIELD_RE.match(cell)
                if keyed:
                    value = keyed.group("value").strip()
                    if value and not re.search(r"\s", value):
                        tokens.setdefault(keyed.group("key").lower(), value)
            self._tokens = tokens
        return self._tokens.get(key)

    def cell(self, key: str) -> str:
        """The first word of the first cell opening ``key=`` (an awk read)."""
        for cell in self.cells:
            if cell.startswith(f"{key}="):
                words = cell[len(key) + 1 :].split()
                return words[0] if words else ""
        return ""


def in_contract_order(
    records: Iterable[ModelWorkLedgerRowRecord],
) -> list[ModelWorkLedgerRowRecord]:
    """Records in the one ordering contract: no sequence first by ``legacy_ordinal`` (file
    order), then by ``ledger_seq``. A stable sort: equal keys keep the order they came in.

    The markdown reader folds in arrival order, not stamp order, so a database read must
    too: a TERMINAL that arrived before a CLAIM stamped earlier does not close it in the file.
    """
    return sorted(
        records, key=lambda r: ledger_order_key(r.ledger_seq, r.legacy_ordinal)
    )


def parse_rows(records: Iterable[ModelWorkLedgerRowRecord]) -> list[LedgerRow]:
    """The records a markdown reader would read; any other line is skipped."""
    rows = []
    for record in records:
        if not _ROW_LINE_RE.match(record.text):
            continue
        match = _ROW_RE.match(record.text.rstrip("\n"))
        if match is not None:
            rows.append(LedgerRow(record, match))
    return rows


def _moment(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _since_cutoff(since: datetime) -> tuple[str, bool] | None:
    """``since`` as a stamp to compare a row's stamp with as text, or None to compare as datetimes.

    A stamp is fixed-width UTC to the second, so text order is time order. A row is before
    ``since`` when its stamp is below the stamp of ``since`` cut to the second, or equal to it
    when ``since`` carries a fraction of a second. A ``since`` with no zone keeps the datetime
    comparison, which refuses it as it always did.
    """
    if since.tzinfo is None:
        return None
    moment = since.astimezone(UTC)
    return (moment.strftime("%Y-%m-%dT%H:%M:%SZ"), moment.microsecond > 0)


def _whole(text: str, value: str) -> bool:
    pattern = rf"(?<![A-Za-z0-9_.-]){re.escape(value)}(?![A-Za-z0-9_.-])"
    return re.search(pattern, text) is not None


def select_rows(
    rows: Sequence[LedgerRow],
    *,
    since: datetime | None = None,
    lane: str | None = None,
    pr: str | None = None,
    ticket: str | None = None,
    kinds: Sequence[str] = (),
    row_ref: str | None = None,
    term: str | None = None,
) -> list[LedgerRow]:
    """The ``query`` verb's filter, every condition as it applies them."""
    wanted = {kind.upper() for kind in kinds}
    matched = []
    cutoff = _since_cutoff(since) if since else None
    for row in rows:
        if since:
            if cutoff is None:
                if _moment(row.stamp) < since:
                    continue
            elif row.stamp < cutoff[0] or (cutoff[1] and row.stamp == cutoff[0]):
                continue
        # A lane, pr, ticket or row id that decides a match is a piece of the row's own text,
        # so a row without it is dropped here before any of its cells are split.
        text = row.text
        if (
            (wanted and row.row_type.upper() not in wanted)
            or (lane and lane not in text)
            or (pr and pr not in text)
            or (ticket and ticket not in text)
            or (row_ref and row_ref not in text)
        ):
            continue
        if lane and lane not in {
            row.token("lane"),
            row.token("from"),
            *(row.token("to") or "").split(","),
        }:
            continue
        if pr and row.token("pr") != pr and not _whole(row.text, pr):
            continue
        if ticket:
            named = ",".join(
                row.value(k) or "" for k in ("ticket", "tickets", "related")
            )
            if ticket not in named.split(",") and not _whole(row.text, ticket):
                continue
        if wanted and row.row_type.upper() not in wanted:
            continue
        if row_ref and row_ref not in {row.token("id"), row.token("re")}:
            continue
        if term and term.casefold() not in row.text.casefold():
            continue
        matched.append(row)
    return matched


def _expired(until: str | None, now: datetime) -> bool:
    """A hold whose until= is unparseable stays in force."""
    if not until:
        return False
    try:
        return _moment(until) < now
    except ValueError:
        return False


_HOLD_ID = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z-[A-Za-z0-9][A-Za-z0-9_.:-]*$"
)
_PR_VALUE = re.compile(r"^[A-Za-z0-9_.-]+#[0-9]+$")


def _pr_refs(row: LedgerRow, key: str) -> frozenset[str]:
    """The ``repo#n`` handles in every ``key=`` cell, lower-cased and comma-split."""
    return frozenset(
        item.strip().lower()
        for value in row.fields.get(key, [])
        for item in value.split(",")
        if item.strip()
    )


def _release_scope(release: LedgerRow) -> frozenset[str] | None:
    """The PRs a RELEASE frees, or None when it frees the whole hold named by ``re=``.

    The reader's rule (OMN-20956): only a RELEASE of a hold id that carries ``pr=`` and no
    ``surface=`` is scoped. A scoped release naming nothing readable frees no PR.
    """
    if release.row_type != "RELEASE" or release.value("surface") is not None:
        return None
    re_value = release.token("re")
    if re_value is None or _HOLD_ID.match(re_value) is None:
        return None
    if release.value("pr") is None:
        return None
    return frozenset(ref for ref in _pr_refs(release, "pr") if _PR_VALUE.match(ref))


def _hold_release_state(
    hold: LedgerRow, releases: Sequence[LedgerRow]
) -> tuple[bool, frozenset[str]]:
    """``(released, freed)``: a plain release ends the hold; scoped releases covering every PR
    of the hold's own ``pr=`` list end it; otherwise they only free those PRs."""
    hold_id = hold.token("id")
    if hold_id is None:
        return False, frozenset()
    freed: set[str] = set()
    for release in releases:
        if release.token("re") != hold_id:
            continue
        scope = _release_scope(release)
        if scope is None:
            return True, frozenset(freed)
        freed |= scope
    covered = _pr_refs(hold, "pr")
    return bool(covered) and covered <= freed, frozenset(freed)


def _hold_standing(
    row: LedgerRow, releases: Sequence[LedgerRow], now: datetime
) -> tuple[str, frozenset[str]]:
    """The one in-force rule: ``released``, ``expired`` (a surface lease past until=) or ``active``."""
    fully, freed = _hold_release_state(row, releases)
    if fully:
        return "released", freed
    if row.token("surface") and _expired(row.token("until"), now):
        return "expired", freed
    return "active", freed


def _releases_by_hold(rows: Sequence[LedgerRow]) -> dict[str | None, list[LedgerRow]]:
    releases: dict[str | None, list[LedgerRow]] = {}
    for row in rows:
        if row.row_type == "RELEASE":
            releases.setdefault(row.token("re"), []).append(row)
    return releases


def ids_in_force(
    rows: Sequence[LedgerRow], *, types: Iterable[str], now: datetime
) -> frozenset[tuple[str, str, bool]]:
    """(id, row id, partly released) of each ``types`` row neither released nor expired. The caller
    drops the stale ones, as the ``holds`` verb does: a partly released hold is never stale."""
    wanted = frozenset(types)
    releases = _releases_by_hold(rows)
    standing = [
        (identifier, row, _hold_standing(row, releases.get(identifier, ()), now))
        for row in rows
        if row.row_type in wanted and (identifier := row.token("id"))
    ]
    return frozenset(
        (identifier, row.record.row_id, bool(freed))
        for identifier, row, (state, freed) in standing
        if state == "active"
    )


def _hold_repos(row: LedgerRow) -> str | None:
    """A hold's repository scope as the pause check reads it: the ``repo=`` cell, else the
    ``repos=`` cell, its list joined by commas (OMN-24233)."""
    listed = row.value("repo") or row.value("repos") or ""
    return ",".join(item for item in re.split(r"[ ,]+", listed) if item) or None


def _hold_view(row: LedgerRow, freed: frozenset[str]) -> ModelWorkLedgerHoldInForce:
    return ModelWorkLedgerHoldInForce(
        hold_id=row.token("id") or "",
        by=row.token("lane") or row.token("from") or "unknown",
        to=row.token("to"),
        repo=_hold_repos(row),
        pr=row.token("pr"),
        surface=row.token("surface"),
        until=row.token("until"),
        freed=tuple(sorted(freed)),
        row=row.record,
    )


def holds_in_force(
    rows: Sequence[LedgerRow],
    *,
    now: datetime,
    pr: str | None = None,
    repo: str | None = None,
    surface: str | None = None,
    to: str | None = None,
) -> tuple[list[ModelWorkLedgerHoldInForce], ModelWorkLedgerHoldCounts]:
    """The ``holds`` verb: HOLD rows with an id, not released (fully), not expired.

    A scoped RELEASE frees only the PRs it names (``freed``); the hold stands for the rest.
    The caller splits the stale ones off (``partition_stale_holds``).
    """
    held = [row for row in rows if row.row_type in _HOLD_TYPES]
    releases = _releases_by_hold(rows)
    active: list[tuple[LedgerRow, frozenset[str]]] = []
    released = expired = legacy = 0
    for row in held:
        identifier = row.token("id")
        if not identifier:
            legacy += 1
            continue
        standing, freed = _hold_standing(row, releases.get(identifier, ()), now)
        if standing == "released":
            released += 1
        elif standing == "expired":
            expired += 1
        else:
            active.append((row, freed))

    def wanted(row: LedgerRow, freed: frozenset[str]) -> bool:
        if pr:
            named = {ref.lower() for ref in (row.token("pr") or "").split(",") if ref}
            if pr.lower() in freed:
                return False
            if pr.lower() not in named and not (
                not named and row.token("repo") == pr.split("#")[0]
            ):
                return False
        if repo and row.token("repo") != repo:
            return False
        if surface and row.token("surface") != surface:
            return False
        addressed = (row.token("to") or "").split(",")
        return not (to and to not in addressed and "all" not in addressed)

    shown = [_hold_view(row, freed) for row, freed in active if wanted(row, freed)]
    counts = ModelWorkLedgerHoldCounts(
        checked=len(held),
        released=released,
        expired=expired,
        legacy_no_id=legacy,
    )
    return shown, counts


def _promise_entry(
    row: LedgerRow, needs_action: bool, now: datetime | None
) -> ModelWorkLedgerInboxEntry:
    """The entry of one open row, marked from a MSG's ``due=``, ``after=`` or ``until=`` cell."""
    plain = ModelWorkLedgerInboxEntry(row=row.record, needs_action=needs_action)
    if row.row_type != "MSG":
        return plain
    due = row.value("due")
    if due:
        try:
            due_time = datetime.fromisoformat(due)
        except ValueError:
            due_time = None
        if due_time is not None and due_time.tzinfo is not None:
            overdue = now is not None and due_time < now
            state = (
                EnumWorkLedgerPromiseState.OVERDUE
                if overdue
                else EnumWorkLedgerPromiseState.PENDING
            )
            return plain.model_copy(
                update={"due": due, "overdue": overdue, "promise": state}
            )
        condition = f"due={due}"
    else:
        condition = next(
            (
                f"{key}={value}"
                for key in ("after", "until")
                if (value := row.value(key))
            ),
            "",
        )
    if not condition:
        return plain
    return plain.model_copy(
        update={
            "promise": EnumWorkLedgerPromiseState.CONDITIONAL,
            "condition": condition,
        }
    )


def inbox(
    rows: Sequence[LedgerRow], lane: str, now: datetime | None = None
) -> ModelWorkLedgerInbox:
    """The ``inbox`` verb for one lane: MSG with no ACK, HOLD with no RELEASE, overdue promises first."""
    acked = {row.token("re") for row in rows if row.row_type == "ACK"}
    released = {row.token("re") for row in rows if row.row_type == "RELEASE"}
    entries = []
    for row in rows:
        if row.row_type not in {"MSG", "HOLD"} or not row.token("id"):
            continue
        addressed = (row.token("to") or "").split(",")
        if lane not in addressed and "all" not in addressed:
            continue
        if row.token("id") in (acked if row.row_type == "MSG" else released):
            continue
        entries.append(
            _promise_entry(row, row.row_type == "HOLD" or lane in addressed, now)
        )
    entries.sort(key=lambda entry: not entry.overdue)
    return ModelWorkLedgerInbox(lane=lane, entries=tuple(entries))


class _Claim:
    __slots__ = ("closed", "lane", "row")

    def __init__(self, lane: str, row: LedgerRow) -> None:
        self.lane = lane
        self.row = row
        self.closed = False


def _named_closes(row: LedgerRow) -> str:
    for key in ("closes-CLAIM", "closes"):
        value = row.cell(key)
        if _STAMP_RE.match(value):
            return value
    return ""


def _close(claims: list[_Claim], closer: LedgerRow, lane: str) -> None:
    named = _named_closes(closer)
    if named and any(c.lane == lane and c.row.stamp == named for c in claims):
        for claim in claims:
            if (
                claim.lane == lane
                and claim.row.stamp == named
                and closer.stamp >= named
            ):
                claim.closed = True
        return
    for claim in claims:
        if claim.lane == lane and not claim.closed and claim.row.stamp < closer.stamp:
            claim.closed = True


def _leases(lane: str, lane_rows: Sequence[LedgerRow]) -> tuple[str, ...]:
    found: list[str] = []
    for row in lane_rows:
        for key in ("lease", "lease-id", "lease_id"):
            value = row.cell(key)
            if value and value != "operator" and value not in found:
                found.append(value)
    if (
        lane.startswith("landing-")
        and len(lane) > len("landing-")
        and lane not in found
    ):
        found.append(lane)
    return tuple(found)


def open_claims(
    rows: Sequence[LedgerRow],
    *,
    lane: str | None = None,
    claims_since: str | None = None,
) -> list[ModelWorkLedgerOpenClaim]:
    """The ``open-claims`` verb: a CLAIM no later TERMINAL or CLOSEOUT closed."""
    claims: list[_Claim] = []
    lane_rows: dict[str, list[LedgerRow]] = {}
    for row in rows:
        owner = row.cell("lane")
        for name in dict.fromkeys((owner, row.cell("from"))):
            if name:
                lane_rows.setdefault(name, []).append(row)
        if row.row_type == "CLAIM" and owner:
            claims.append(_Claim(owner, row))
        elif row.row_type in _CLOSING_TYPES and owner:
            _close(claims, row, owner)
    shown = sorted(
        (
            c
            for c in claims
            if not c.closed
            and (not claims_since or c.row.stamp >= claims_since)
            and (not lane or c.lane == lane)
        ),
        key=lambda c: c.row.stamp,
    )
    answers = []
    for claim in shown:
        own = [r for r in lane_rows.get(claim.lane, []) if r.stamp >= claim.row.stamp]
        newest = max(own, key=lambda r: r.stamp) if own else claim.row
        answers.append(
            ModelWorkLedgerOpenClaim(
                lane=claim.lane,
                claim=claim.row.record,
                ticket=claim.row.cell("ticket") or claim.row.cell("tickets") or "none",
                pr=claim.row.cell("pr") or "none",
                plan=claim.row.cell("plan") or "none",
                newest_row_stamp=newest.stamp,
                newest_row_kind=newest.row_type,
                rows=len(own),
                host=claim.row.cell("host") or "none",
                run=claim.row.cell("run") or "none",
                leases=_leases(claim.lane, lane_rows.get(claim.lane, [])),
            )
        )
    return answers


def newest_per_lane(
    rows: Sequence[LedgerRow], *, kinds: Sequence[str] = ()
) -> list[LedgerRow]:
    """The last row each ``lane=`` cell names, in the order those rows stand."""
    wanted = {kind.upper() for kind in kinds}
    newest: dict[str, LedgerRow] = {}
    for row in rows:
        owner = row.cell("lane")
        if owner and (not wanted or row.row_type.upper() in wanted):
            newest[owner] = row
    return sorted(newest.values(), key=lambda r: r.record.row_ts)


def utc_days(since: datetime, until: datetime) -> list[str]:
    """Every UTC day from ``since`` to ``until``, both included."""
    day = since.astimezone(UTC).date()
    last = until.astimezone(UTC).date()
    days = []
    while day <= last:
        days.append(day.isoformat())
        day = day.fromordinal(day.toordinal() + 1)
    return days


def window_parity(
    days: Sequence[str], receipts: Sequence[LedgerRow]
) -> ModelWorkLedgerParity:
    """The newest receipt per day decides that day; any not-exact day makes the
    window not exact, and a day with no receipt leaves it unmeasured."""
    newest: dict[str, LedgerRow] = {}
    for receipt in receipts:
        named = receipt.token("day")
        if named is not None and named in days:
            newest[named] = receipt
    found = []
    for day in days:
        row = newest.get(day)
        if row is None:
            found.append(ModelWorkLedgerParityDay(day=day, exact=None))
            continue
        exact = row.token("exact")
        found.append(
            ModelWorkLedgerParityDay(
                day=day,
                exact=None if exact not in {"yes", "no"} else exact == "yes",
                missing=_count(row.token("missing")),
                extra=_count(row.token("extra")),
                receipt_row_id=row.record.row_id,
                exact_kinds=_parse_exact_kinds(row.token("exact_kinds")),
            )
        )
    if any(d.exact is False for d in found):
        status = EnumWorkLedgerParityStatus.NOT_EXACT
    elif found and all(d.exact for d in found):
        status = EnumWorkLedgerParityStatus.EXACT
    else:
        status = EnumWorkLedgerParityStatus.UNMEASURED
    return ModelWorkLedgerParity(status=status, days=tuple(found))


def _count(value: str | None) -> int | None:
    return int(value) if value is not None and value.isdigit() else None


def _parse_exact_kinds(value: str | None) -> dict[str, bool]:
    """Parse a receipt's exact_kinds cell: ``KIND:yes|no`` pairs, comma-separated."""
    if value is None:
        return {}
    out: dict[str, bool] = {}
    for pair in value.split(","):
        pair = pair.strip()
        if not pair:
            continue
        if ":" not in pair:
            continue
        kind, flag = pair.split(":", 1)
        kind = kind.strip()
        flag = flag.strip().lower()
        if not kind or flag not in {"yes", "no"}:
            continue
        out[kind] = flag == "yes"
    return out


def kinds_complete(
    parity: ModelWorkLedgerParity | None,
    kinds: Sequence[str],
    *,
    unmeasured_days_allowed: int,
) -> str:
    """ "The empty string when the window's parity proves every named kind complete, else a short reason."""
    if parity is None or not parity.days:
        return "no_days"
    days = parity.days
    # A daily receipt is appended after its day ends, so only the trailing days of the
    # window may lack one; an unmeasured day before a measured one is a hole.
    trailing = 0
    for day in reversed(days):
        if day.exact is not None:
            break
        trailing += 1
    unmeasured = sum(1 for d in days if d.exact is None)
    if unmeasured > unmeasured_days_allowed or unmeasured > trailing:
        return "unmeasured"
    measured = [d for d in days if d.exact is not None]
    for day in measured:
        if not day.exact_kinds:
            return f"no_kinds@{day.day}"
        for kind in kinds:
            if day.exact_kinds.get(kind.upper()) is not True:
                return f"incomplete:{kind.upper()}@{day.day}"
    return ""


__all__ = [
    "FIELD_RE",
    "RULING_TYPES",
    "LedgerRow",
    "holds_in_force",
    "inbox",
    "kinds_complete",
    "newest_per_lane",
    "open_claims",
    "parse_rows",
    "select_rows",
    "utc_days",
    "window_parity",
]
