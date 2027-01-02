# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The owner step: an item with no running lane past its bound gets exactly one owner lane (OMN-25981, plan 3.3).

The pattern is the host drift owner dispatch's (node_host_drift_owner_dispatch_effect): the brief is completed and
checked through the lane-brief path, only a brief that passed goes to the remote-lane runner, and a placement that
failed is reported and retried by the next pass. Three things keep one lane per item:

* the live CLAIM: the owner lane's CLAIM carries ``cause=<cause_prefix>:<item id>`` (the runner's ``--cause``), and an
  item a live CLAIM names has a running lane (the host drift dispatch's covered-cause read);
* the ledger's own ``state=owned`` transition, appended after the lane started, in place of the host drift
  dispatch's dispatch-record file, so no store sits beside the ledger;
* the reservation of (item, revision, unowned since, generation): the owner lane's name is that key's, and on the
  Temporal path the owner step runs as a child workflow whose id is that key, so a rerun, a second tick or a second
  worker cannot start it twice (the engine's workflow-id uniqueness, not a lease of ours).

The step assigns an owner and nothing else: every item is folded and every skip names a timing or placement fact.

The open-work tracker is the fifth source: its text arrives on the request, the open-work roll reads its rows, and a row
seen for the first time gets the node's ``kind=item`` row, which is what its age is counted from. An open row with a
next step is one item keyed by its row id. Its owner cell is not ownership: only a live lane whose CLAIM names the row
id (or the item's cause) is. A closed row and a row parked on the operator until a later date are no items.

A CLAIM that no TERMINAL closed counts as a running lane only for the settings record's ``claim_live_hours``.

A send on a pinned host goes again once without the pin, on the same brief, only when the runner's own no-host line of that attempt is there and it neither queued nor mirrored the order; exit 75 alone never resends.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

from omnimarket.models.open_work_roll import (
    ModelOpenRow,
    ModelOpenWorkRollRequest,
    ModelOpenWorkRollResult,
)
from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelPlaceOutcome,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.protocols import (
    ProtocolBriefPreparer,
    ProtocolLaneRunner,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.handlers.item_fold import (
    _index,
    _record,
    _rows,
    _Seed,
    fold_items,
    item_id_for,
    moment,
    stamp_of,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.models import (
    EnumItemSource,
    EnumItemState,
    EnumOwnerSkip,
    ModelItemOwnerRequest,
    ModelItemOwnerResult,
    ModelItemRecord,
    ModelOwnerDue,
    ModelOwnerPlaced,
    ModelOwnerPlan,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.overlay import (
    ModelItemOwnerOverlay,
    ModelItemOwnerPolicy,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.protocols import (
    LedgerUnreadableError,
    PlanOwnerUnreadableError,
    ProtocolItemReservation,
    ProtocolLedgerRows,
    ProtocolPlanOwnerMissing,
    ProtocolRowAppender,
    RowAppendFailedError,
)

#: A tracker row id is one token holding a digit (``W9859``); a row without one has nothing a lane can name.
_ROW_ID = re.compile(r"[A-Za-z]+-?\d+[A-Za-z]?")
_TRACKER_REF = "tracker row "
#: Every STATUS row the fold reads carries this cell: an owner binding, a first sighting, an operator ask and its close.
_ITEM_CELL = "item="


#: One page of the open CLAIMs: the cursor and the oldest claim stamp that can still be live.
ClaimPage = Callable[[str | None, str], ModelWorkLedgerQueryResult]
Page = Callable[[str | None], ModelWorkLedgerQueryResult]


def _pages(
    page: Page, kind: EnumWorkLedgerQueryKind
) -> Iterator[ModelWorkLedgerQueryResult]:
    """The read node bounds each answer: from the first page on, follow ``next_cursor`` until there is none."""
    seen: set[str] = set()
    cursor = None
    while True:
        answer = page(cursor)
        if answer.query is not kind or answer.truncated:
            raise LedgerUnreadableError(f"incomplete {kind.value} page")
        yield answer
        cursor = answer.next_cursor
        if cursor is None:
            return
        if not cursor or cursor in seen:
            raise LedgerUnreadableError(f"invalid {kind.value} cursor")
        seen.add(cursor)


def read_open_claims(page: Page) -> tuple[str, ...]:
    """Every open CLAIM the query selects, as its original row, which can name a tracker row in prose."""
    claims: list[str] = []
    for answer in _pages(page, EnumWorkLedgerQueryKind.OPEN_CLAIMS):
        if answer.matched != len(answer.open_claims):
            raise LedgerUnreadableError("incomplete open-claims page")
        claims.extend(e.claim.raw_row or e.claim.text for e in answer.open_claims)
    return tuple(claims)


def window_rows_request(kind: str, since: str) -> dict[str, object]:
    """The rows query of one kind's window. STATUS rows without an ``item=`` cell are never read by the fold and
    outnumber the row limit many times over, so the query leaves them in the store."""
    request: dict[str, object] = {"query": "rows", "kinds": [kind], "since": since}
    if kind == "STATUS":
        request["term"] = _ITEM_CELL
    return request


def read_window_rows(page: Page, row_limit: int) -> list[str]:
    """Every row of one window, oldest first; a window of more than ``row_limit`` rows is not read."""
    lines: list[str] = []
    matched = 0
    for answer in _pages(page, EnumWorkLedgerQueryKind.ROWS):
        matched = answer.matched
        if matched > row_limit:
            raise LedgerUnreadableError(
                f"ledger rows hit the row limit {row_limit}: the window is not read"
            )
        lines.extend(row.raw_row or row.text for row in answer.rows)
    if len(lines) != matched:
        raise LedgerUnreadableError(
            f"ledger rows read {len(lines)} of {matched}: the window is not read whole"
        )
    return lines


def live_claim_rows(
    rows: tuple[str, ...], now: str, policy: ModelItemOwnerPolicy
) -> tuple[str, ...]:
    """The rows without the CLAIMs that never closed and are past a lane's life: those name no running lane."""
    oldest = stamp_of(moment(now) - timedelta(hours=policy.claim_live_hours))
    parsed = _rows(rows)
    closed = {
        row.token("lane"): row.stamp for row in parsed if row.row_type == "TERMINAL"
    }
    dead = {
        row.text
        for row in parsed
        if row.row_type == "CLAIM"
        and row.stamp < oldest
        and closed.get(row.token("lane"), "") < row.stamp
    }
    return tuple(line for line in rows if line.strip() not in dead)


def tracker_items(
    rows: tuple[str, ...],
    tracker_rows: tuple[ModelOpenRow, ...],
    now: str,
    policy: ModelItemOwnerPolicy,
) -> tuple[ModelItemRecord, ...]:
    """Pure: one item per open tracker row with a next step, with its owner state read from the ledger rows."""
    parsed = _rows(live_claim_rows(rows, now, policy))
    index = _index(parsed, policy)
    at = moment(now)
    claims = [
        (row.stamp, row.token("lane") or "", row.text)
        for row in parsed
        if row.row_type == "CLAIM"
    ]
    records: dict[str, ModelItemRecord] = {}
    for tracked in tracker_rows:
        row_id = tracked.row_ref
        if (
            tracked.closed
            or tracked.parked
            or not tracked.next_step
            or not _ROW_ID.fullmatch(row_id)
        ):
            continue
        item_id = item_id_for(EnumItemSource.TRACKER, row_id)
        first_seen = index.item_rows.get(item_id, now)
        seed = _Seed(
            item_id,
            EnumItemSource.TRACKER,
            f"{_TRACKER_REF}{row_id}",
            first_seen,
            # Keyed by the row id alone: a reworded next step is the same item, so it gets no second lane.
            hashlib.sha256(f"tracker|{row_id}".encode()).hexdigest()[:12],
            summary=" ".join(tracked.next_step.split())[: policy.summary_limit],
            done=any(s >= first_seen for s in index.closed.get(item_id, ())),
        )
        record = _record(seed, index, policy, at)
        named = re.compile(rf"(?<![A-Za-z0-9]){re.escape(row_id)}(?![A-Za-z0-9])")
        live: str | None = None
        unowned_since = record.unowned_since
        for stamp, lane, text in claims:
            if not lane or not named.search(text):
                continue
            ends = [t for t in index.terminals_by_lane.get(lane, ()) if t >= stamp]
            if ends:
                unowned_since = max(unowned_since, ends[0])
            else:
                live = lane
        update: dict[str, object] = {"unowned_since": unowned_since}
        if live and record.running_lane is None and not seed.done:
            update |= {
                "state": EnumItemState.OWNED,
                "running_lane": live,
                "accountable_owner": record.accountable_owner or live,
            }
        records.setdefault(item_id, record.model_copy(update=update))
    return tuple(records.values())


def _without_host_pin(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The argv with a host pin removed: ``--host X`` or ``--host=X``."""
    args: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--host" and index + 1 < len(argv):
            index += 2
        elif arg.startswith("--host="):
            index += 1
        else:
            args.append(arg)
            index += 1
    return tuple(args)


def _no_host_unheld(outcome: ModelPlaceOutcome) -> bool:
    """True on the runner's own no-host line of this attempt when it neither queued nor mirrored the order.

    On the three other lines the runner holds a copy of the order, or will, so a resend would start a second one.
    """
    if outcome.started or outcome.exit_code != 75:
        return False
    lines = [line.strip() for line in outcome.said.splitlines()]
    held = (
        "REMOTE-LANE-QUEUED ",
        "REMOTE-LANE-NOT-QUEUED ",
        "REMOTE-LANE-HOST-RUNNER ",
    )
    return any(line.startswith("REMOTE-LANE-NO-HOST ") for line in lines) and not any(
        line.startswith(held) for line in lines
    )


def _cell(value: str) -> str:
    return " ".join(value.replace("|", " ").split())


def _binding_mark(item: ModelItemRecord) -> str:
    """When this binding's wait began. The generation counts only the owner rows still inside the window, so it
    starts again once they age out; this stamp only moves forward, so an owner lane's name is not used twice."""
    return f"{int(moment(item.unowned_since).timestamp()):x}"


def owner_lane(
    policy: ModelItemOwnerPolicy, item: ModelItemRecord, generation: int
) -> str:
    hexed = item.item_id.split("-", 1)[1]
    return f"{policy.lane_prefix}-{hexed}-{_binding_mark(item)}-g{generation}"


def reservation_key(item: ModelItemRecord, generation: int) -> str:
    return f"{item.item_id}-r{item.revision}-{_binding_mark(item)}-g{generation}"


def plan_owners(
    items: tuple[ModelItemRecord, ...], now: str, policy: ModelItemOwnerPolicy
) -> ModelOwnerPlan:
    """Pure: which items are due an owner lane at ``now``, oldest unowned first, at most ``lane_cap``."""
    at = moment(now)
    bound = timedelta(minutes=policy.owner_after_minutes)
    skipped: list[tuple[str, EnumOwnerSkip]] = []
    due: list[ModelItemRecord] = []
    for item in items:
        if item.state is EnumItemState.DONE:
            skipped.append((item.item_id, EnumOwnerSkip.DONE))
        elif item.running_lane is not None:
            skipped.append((item.item_id, EnumOwnerSkip.RUNNING))
        elif at - moment(item.unowned_since) < bound:
            skipped.append((item.item_id, EnumOwnerSkip.YOUNG))
        else:
            due.append(item)
    due.sort(key=lambda item: (item.unowned_since, item.item_id))
    for item in due[policy.lane_cap :]:
        skipped.append((item.item_id, EnumOwnerSkip.CAP))
    return ModelOwnerPlan(
        items=items,
        due=tuple(
            ModelOwnerDue(
                item=item,
                lane=owner_lane(policy, item, item.generation + 1),
                generation=item.generation + 1,
                reservation_key=reservation_key(item, item.generation + 1),
            )
            for item in due[: policy.lane_cap]
        ),
        skipped=tuple(skipped),
    )


def render_owned_row(
    policy: ModelItemOwnerPolicy, due: ModelOwnerDue, now: str, run_id: str, ticket: str
) -> str:
    """The plan 3.3 transition: ``state=owned owner=<lane>`` with the item revision and the run id."""
    item = due.item
    return " | ".join(
        [
            now,
            "STATUS",
            f"lane={policy.node_lane}",
            f"actor={policy.node_actor}",
            "model=none",
            f"ticket={ticket}",
            f"item={item.item_id}",
            "state=owned",
            f"owner={due.lane}",
            f"rev={item.revision}",
            f"run={_cell(run_id)}",
            f"gen={due.generation}",
            f"source={item.source.value}",
            f"owner lane {due.lane} placed for item {item.item_id} ({item.source.value}, "
            f"unowned since {item.unowned_since}; accountable owner {item.accountable_owner or 'none'})",
        ]
    )


def render_seen_row(
    policy: ModelItemOwnerPolicy, item: ModelItemRecord, now: str, ticket: str
) -> str:
    """The first sighting of a tracker item, the stamp its age is counted from."""
    return " | ".join(
        [
            now,
            "STATUS",
            f"lane={policy.node_lane}",
            f"actor={policy.node_actor}",
            "model=none",
            f"ticket={ticket}",
            f"item={item.item_id}",
            "kind=item",
            f"source={item.source.value}",
            f"{_cell(item.source_ref)} first seen with a next step",
        ]
    )


def read_tracker(
    tracker: Callable[[ModelOpenWorkRollRequest], ModelOpenWorkRollResult],
    table_text: str,
    now: str,
) -> tuple[ModelOpenRow, ...]:
    """The tracker's open rows, read by the open-work roll; no table, no rows."""
    if not table_text:
        return ()
    return tracker(ModelOpenWorkRollRequest(table_text=table_text, now=now)).open_rows


def render_brief(
    due: ModelOwnerDue, policy: ModelItemOwnerPolicy, now: str, sections: str
) -> str:
    item = due.item
    return (
        "Owner lane: an item with no owner past its bound\n\n"
        f"Item: {item.item_id} (source {item.source.value}, revision {item.revision})\n"
        f"Lane: {due.lane} (binding {due.generation})\n"
        f"Source event: {item.source_ref}\n"
        f"Ticket: {item.ticket or 'none'}; PR: {item.pr or 'none'}\n"
        f"Accountable owner before this lane: {item.accountable_owner or 'none'}\n"
        f"First seen: {item.first_seen_at}; unowned since {item.unowned_since}; read at {now}\n"
        f"What the source said: {item.summary or 'nothing quoted'}\n\n"
        "You own this item. Read the source event and its lane, ticket or ruling on the ledger, find what is still "
        "undone, and do it through the sanctioned path for its kind, or record why it is already done with the "
        "evidence (a merged pull request, a TERMINAL, a RULING or a read-back receipt). "
        f"Cite cause={policy.cause_prefix}:{item.item_id} in your CLAIM. A blocked end is reported with its evidence; "
        "the next pass gives the item a new lane.\n\n"
        f"{sections}\n"
    )


class HandlerItemOwnerDispatch:
    """``handle(request) -> result`` over the injected rows, plan rules, reservation, briefs, runner and appender."""

    def __init__(
        self,
        *,
        overlay: ModelItemOwnerOverlay,
        rows: ProtocolLedgerRows,
        plan_owner: ProtocolPlanOwnerMissing,
        reservation: ProtocolItemReservation,
        briefs: ProtocolBriefPreparer,
        runner: ProtocolLaneRunner,
        appender: ProtocolRowAppender,
        runner_path: str,
        claude_dir: str,
        clock: Callable[[], datetime],
        tracker: Callable[[ModelOpenWorkRollRequest], ModelOpenWorkRollResult],
        claim_page: ClaimPage | None = None,
    ) -> None:
        self._tracker = tracker
        self._claim_page = claim_page
        self._overlay = overlay
        self._rows = rows
        self._plan_owner = plan_owner
        self._reservation = reservation
        self._briefs = briefs
        self._runner = runner
        self._appender = appender
        self._runner_path = runner_path
        self._claude_dir = claude_dir
        self._clock = clock

    def _now(self) -> str:
        return stamp_of(self._clock().astimezone(UTC))

    def _plan_rules(self) -> tuple[str, ...]:
        try:
            return self._plan_owner.read()
        except PlanOwnerUnreadableError:
            # Source c is read again next pass; the other three sources still get owners.
            return ()

    def live_rows(self, rows: tuple[str, ...], now: str) -> tuple[str, ...]:
        """The rows the pass and the reading judge owners from."""
        return live_claim_rows(rows, now, self._overlay.policy)

    def read_tracker_items(
        self,
        rows: tuple[str, ...],
        tracker: str | tuple[ModelOpenRow, ...],
        now: str,
    ) -> tuple[ModelItemRecord, ...]:
        """Use the same live claims for a table read and the row rechecked at placement."""
        tracked = (
            read_tracker(self._tracker, tracker, now)
            if isinstance(tracker, str)
            else tracker
        )
        if not tracked:
            return ()
        policy = self._overlay.policy
        claim_page = self._claim_page
        if claim_page is not None:
            since = stamp_of(moment(now) - timedelta(hours=policy.claim_live_hours))
            rows += read_open_claims(lambda cursor: claim_page(cursor, since))
        return tracker_items(rows, tracked, now, policy)

    def plan(self, tracker_table: str = "", *, record: bool = True) -> ModelOwnerPlan:
        """Read the rows and the plan rules, fold the items and name the due ones; raises LedgerUnreadableError."""
        return self._plan(tracker_table, record=record)

    def _plan(
        self, tracker: str | tuple[ModelOpenRow, ...], *, record: bool
    ) -> ModelOwnerPlan:
        now = self._now()
        policy = self._overlay.policy
        rows = self.live_rows(self._rows.read(), now)
        items = fold_items(rows, self._plan_rules(), now, policy).items
        items += self.read_tracker_items(rows, tracker, now)
        if record:
            self._record_first_sightings(items, rows, now)
        return plan_owners(items, now, policy)

    def _record_first_sightings(
        self,
        items: tuple[ModelItemRecord, ...],
        rows: tuple[str, ...],
        now: str,
    ) -> None:
        policy = self._overlay.policy
        for item in items:
            if item.source is not EnumItemSource.TRACKER or any(
                f"item={item.item_id}" in row and "kind=item" in row for row in rows
            ):
                continue
            try:
                self._appender.append(
                    render_seen_row(policy, item, now, self._overlay.dispatch.ticket)
                )
            except RowAppendFailedError:
                # Unrecorded, so the item reads new again and the next pass records it.
                return

    def place(
        self,
        due: ModelOwnerDue,
        run_id: str,
        *,
        dry_run: bool = False,
    ) -> ModelOwnerPlaced:
        """Re-read the item, and when it is still due at this generation, place its lane and write the owner on it."""
        # A tracker item is re-read from the ledger alone: the row it was planned from is on the due item.
        tracked = (
            (
                ModelOpenRow(
                    row_ref=due.item.source_ref.removeprefix(_TRACKER_REF),
                    owner_cell="",
                    next_step=due.item.summary,
                    closed=False,
                    parked=False,
                ),
            )
            if due.item.source is EnumItemSource.TRACKER
            else ()
        )
        current = {
            plan.item.item_id: plan for plan in self._plan(tracked, record=False).due
        }.get(due.item.item_id)
        if current is None or current.reservation_key != due.reservation_key:
            return ModelOwnerPlaced(
                item_id=due.item.item_id,
                lane=due.lane,
                generation=due.generation,
                started=False,
                skip=EnumOwnerSkip.RUNNING,
                detail="no longer due at this generation on the re-read",
            )
        overlay = self._overlay
        now = self._now()
        sections = overlay.brief.sections
        prepared = self._briefs.prepare(
            lane=due.lane,
            name=f"{due.lane}-brief.md",
            text=render_brief(
                due,
                overlay.policy,
                now,
                f"{sections.exemplars}\n{sections.seams}\n{sections.runtime}\n{sections.delegation}",
            ),
        )
        base = {
            "item_id": due.item.item_id,
            "lane": due.lane,
            "generation": due.generation,
            "brief_path": prepared.path,
            "brief_sha256": prepared.sha256,
        }
        if not prepared.passed:
            return ModelOwnerPlaced(
                **base,
                started=False,
                skip=EnumOwnerSkip.BRIEF_CHECK_FAILED,
                detail=prepared.detail,
            )
        if dry_run:
            return ModelOwnerPlaced(
                **base,
                started=False,
                skip=EnumOwnerSkip.DRY_RUN,
                detail=" ".join(self.argv(prepared.path, due)),
            )
        argv = self.argv(prepared.path, due)
        outcome = self._runner.place(argv)
        resend_detail = ""
        if _no_host_unheld(outcome):
            unpinned = _without_host_pin(argv)
            if unpinned != argv:
                outcome = self._runner.place(unpinned)
                resend_detail = (
                    "the pinned host took no lane; sent again without the pin: "
                    f"{outcome.detail}"
                )
        if not outcome.started:
            return ModelOwnerPlaced(
                **base,
                started=False,
                skip=EnumOwnerSkip.PLACEMENT_FAILED,
                detail=resend_detail or outcome.detail,
            )
        row = render_owned_row(
            overlay.policy, due, self._now(), run_id, overlay.dispatch.ticket
        )
        try:
            self._appender.append(row)
        except RowAppendFailedError as exc:
            # The lane runs and its CLAIM names the item's cause, so the next pass reads it as the running lane.
            return ModelOwnerPlaced(
                **base,
                started=True,
                detail=f"lane started; owner row not appended: {exc}",
            )
        return ModelOwnerPlaced(
            **base,
            started=True,
            owned_row=row,
            detail=resend_detail or outcome.detail,
        )

    def handle(self, request: ModelItemOwnerRequest) -> ModelItemOwnerResult:
        plan = self.plan(request.tracker_table, record=not request.dry_run)
        placed: list[ModelOwnerPlaced] = []
        skipped = list(plan.skipped)
        for due in plan.due:
            if not self._reservation.reserve(due.reservation_key):
                skipped.append((due.item.item_id, EnumOwnerSkip.RESERVED))
                continue
            placed.append(self.place(due, request.run_id, dry_run=request.dry_run))
        return ModelItemOwnerResult(
            run_id=request.run_id,
            items=plan.items,
            placed=tuple(placed),
            skipped=tuple(skipped),
        )

    def argv(self, brief_path: str, due: ModelOwnerDue) -> tuple[str, ...]:
        dispatch = self._overlay.dispatch
        return (
            dispatch.interpreter,
            self._runner_path,
            dispatch.subcommand,
            "--brief",
            brief_path,
            "--lane",
            due.lane,
            "--model",
            dispatch.model,
            "--ticket",
            dispatch.ticket,
            "--cause",
            f"{self._overlay.policy.cause_prefix}:{due.item.item_id}",
            *(("--claude-dir", self._claude_dir) if self._claude_dir else ()),
            *(arg for plugin in dispatch.plugins for arg in ("--plugin", plugin)),
            *dispatch.extra_args,
        )


__all__ = [
    "HandlerItemOwnerDispatch",
    "live_claim_rows",
    "owner_lane",
    "plan_owners",
    "read_open_claims",
    "read_tracker",
    "read_window_rows",
    "render_brief",
    "render_owned_row",
    "render_seen_row",
    "reservation_key",
    "tracker_items",
    "window_rows_request",
]
