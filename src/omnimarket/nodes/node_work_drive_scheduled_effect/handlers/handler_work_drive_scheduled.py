# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list of changes waiting for a next step, made on the runtime's tick.

handle takes the runtime tick. A tick inside the overlay's interval returns nothing. A due tick reads the rows of the
window once, reads the state of the changes those rows name, asks node_work_drive_compute about each change and returns
the run event and the list. A page of the record that cannot be read is a failed run event that says unread, and no list
is published. A change that cannot be read is listed by name and stops no other change. Nothing is placed, marked,
merged or written. A claim holds a change only while its run has a live process on a lab host; a claim whose host could not
be read leaves a change that would otherwise be due listed as unread.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Literal

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.lane_settlement import (
    ModelHostRuns,
    ModelLaneHost,
    ModelLaneRunsSettings,
)
from omnimarket.models.model_reading import ModelLedgerEvidenceRow
from omnimarket.models.node_overlays.model_node_overlays import (
    ModelPrStateReadOverlay,
)
from omnimarket.models.pr_state.model_pr_state_page_fetch import (
    ModelPrStatePageRequest,
)
from omnimarket.models.pr_state.model_pr_state_projection_page import (
    ModelPrStateProjectionPage,
    ModelPrStateProjectionRefusal,
)
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.models.work_drive.model_work_drive_compute import (
    EnumChangeState,
    ModelChangeNow,
    ModelWorkDriveAnswer,
    ModelWorkDriveComputeRequest,
    ModelWorkRow,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_lane_runs import read_host
from omnimarket.nodes.node_pr_state_read_effect.freshness_judgement import (
    judge_row_freshness,
)
from omnimarket.nodes.node_pr_state_read_effect.policy import load_pr_state_read_policy
from omnimarket.nodes.node_pr_state_read_effect.ports.protocol_pr_state_page_source import (
    ProtocolPrStatePageSource,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    build_row_source,
    read_queries,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ModelLedgerRead,
    ProtocolLedgerRowSource,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.container.container_work_drive import (
    CONTRACT_SECTION,
    HOST_TABLE_ERROR,
    HOST_TABLE_SOURCE,
    OPEN_CLIENT,
    PAGE_SOURCE,
    WORK_DRIVE_COMPUTE,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.models import (
    ModelWorkDriveScheduleOverlay,
    ModelWorkDriveStep,
    ModelWorkDriveSteps,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.protocols.protocol_projection_client import (
    ProtocolProjectionClient,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.protocols.protocol_work_drive_compute import (
    ProtocolWorkDriveCompute,
)

NODE_NAME = "node_work_drive_scheduled_effect"
# The record of the settings store that already holds the address of the pull request state projection.
PR_STATE_READ_NODE = "node_pr_state_read_effect"

# A stored address record that is invalid is as unread as one that cannot be loaded.
_ADDRESS_ERRORS: tuple[type[Exception], ...] = (
    NodeOverlayError,
    *SETTINGS_UNLOADABLE_ERRORS,
)
_ROW_TYPES = ("CLAIM", "TERMINAL", "HOLD", "RELEASE")
_PR_CELL = re.compile(
    r"(?:(?P<owner>[\w.-]+)/)?(?P<name>[\w.-]+)#(?P<number>[1-9][0-9]*)"
)
_HEAD_CELL = re.compile(r"[0-9a-f]{7,40}")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"

Change = tuple[str, int]


def _changes_named(cell: str | None, repositories: Sequence[str]) -> list[Change]:
    """The changes a pr cell names; a short name takes the owner the overlay gives that repository."""
    named: list[Change] = []
    for part in (cell or "").split(","):
        match = _PR_CELL.fullmatch(part.strip())
        if match is None:
            continue
        name = match["name"]
        if match["owner"]:
            repository = f"{match['owner']}/{name}"
        else:
            repository = next(
                (r for r in repositories if r.rsplit("/", 1)[-1] == name), name
            )
        named.append((repository, int(match["number"])))
    return named


def _work_row(row: ModelLedgerEvidenceRow, *, lane_ended: bool = False) -> ModelWorkRow:
    """One row by its typed cells only; no word of its sentence is read."""
    head = row.cells.get("head", "").lower()
    return ModelWorkRow(
        stamp=row.stamp.astimezone(UTC).strftime(_STAMP),
        row_id=row.key,
        kind=row.row_type,
        lane=row.lane or "",
        outcome=row.cells.get("outcome"),
        head=head if _HEAD_CELL.fullmatch(head) else None,
        verdict=row.cells.get("verdict"),
        lane_ended=lane_ended,
    )


def _terminal_stamps(rows: Sequence[ModelLedgerEvidenceRow]) -> dict[str, datetime]:
    terminal_stamp: dict[str, datetime] = {}
    for row in rows:
        if row.row_type == "TERMINAL" and row.lane:
            current = terminal_stamp.get(row.lane)
            if current is None or row.stamp > current:
                terminal_stamp[row.lane] = row.stamp
    return terminal_stamp


def _ended(row: ModelLedgerEvidenceRow, terminal_stamp: dict[str, datetime]) -> bool:
    if row.row_type != "CLAIM" or not row.lane:
        return False
    latest = terminal_stamp.get(row.lane)
    return latest is not None and row.stamp <= latest


def _rows_by_change(
    rows: Sequence[ModelLedgerEvidenceRow],
    repositories: Sequence[str],
    running: frozenset[str],
    answered: frozenset[str],
) -> tuple[dict[Change, list[ModelWorkRow]], set[Change]]:
    """Each change the pr cells name, with its rows and the claims that name only its ticket."""
    terminal_stamp = _terminal_stamps(rows)

    def lane_ended(row: ModelLedgerEvidenceRow) -> bool:
        if row.row_type != "CLAIM":
            return False
        if _ended(row, terminal_stamp):
            return True
        return row.cells.get("run") not in running

    def unread(row: ModelLedgerEvidenceRow) -> bool:
        if row.row_type != "CLAIM" or _ended(row, terminal_stamp):
            return False
        run = row.cells.get("run")
        if not run or run in running:
            return False
        return row.cells.get("host") not in answered

    changes: dict[Change, list[ModelWorkRow]] = {}
    unread_changes: set[Change] = set()
    tickets: dict[str, set[Change]] = {}
    unnamed: list[ModelLedgerEvidenceRow] = []
    for row in rows:
        named = _changes_named(row.cells.get("pr"), repositories)
        for change in named:
            changes.setdefault(change, []).append(
                _work_row(row, lane_ended=lane_ended(row))
            )
            if unread(row):
                unread_changes.add(change)
            if ticket := row.cells.get("ticket"):
                tickets.setdefault(ticket, set()).add(change)
        if row.row_type == "CLAIM" and not row.cells.get("pr"):
            unnamed.append(row)
    for row in unnamed:
        for change in tickets.get(row.cells.get("ticket", ""), ()):
            changes[change].append(_work_row(row, lane_ended=lane_ended(row)))
            if unread(row):
                unread_changes.add(change)
    return changes, unread_changes


def _holds_on(
    change: Change,
    holds: Sequence[ModelLedgerEvidenceRow],
    releases: Sequence[ModelLedgerEvidenceRow],
    repositories: Sequence[str],
) -> tuple[str, ...]:
    """The text of each HOLD row in force on the change: it names the change or its repository, and no release lifts it."""
    texts: list[str] = []
    short = change[0].rsplit("/", 1)[-1]
    for hold in holds:
        hold_id = hold.cells.get("id")
        if not hold_id:
            continue
        if hold.cells.get("pr"):
            if change not in _changes_named(hold.cells["pr"], repositories):
                continue
        elif (
            hold.cells.get("surface")
            or hold.cells.get("repo", "").rsplit("/", 1)[-1] != short
        ):
            continue
        lifted = any(
            release.cells.get("re") == hold_id
            and (
                not release.cells.get("pr")
                or change in _changes_named(release.cells["pr"], repositories)
            )
            for release in releases
        )
        if not lifted:
            texts.append(hold.raw)
    return tuple(texts)


def _state_of(
    change: Change,
    page: ModelPrStateProjectionPage | ModelPrStateProjectionRefusal,
    now: datetime,
    holds: tuple[str, ...] | None,
) -> ModelChangeNow:
    """The change as the page shows it; an absent, refused or too old row is not fresh."""
    matches: list[ModelPrStateRow] = []
    if isinstance(page, ModelPrStateProjectionPage):
        matches = [
            row
            for row in page.rows
            if (row.repo, row.pr_number) == change
            or (row.repo, row.pr_number) == (change[0].rsplit("/", 1)[-1], change[1])
        ]
    if not matches:
        return ModelChangeNow(
            state=None, draft=None, head=None, fresh=False, holds=holds
        )
    row = max(matches, key=lambda candidate: candidate.observed_at)
    judgement = judge_row_freshness(row, now, load_pr_state_read_policy())
    return ModelChangeNow(
        state=EnumChangeState(row.state.value.upper()),
        draft=row.draft,
        head=row.head_sha if len(row.head_sha) >= 7 else None,
        fresh=judgement.fresh,
        holds=holds,
    )


def _listed(
    change: Change, answer: ModelWorkDriveAnswer, now: ModelChangeNow
) -> ModelWorkDriveStep:
    return ModelWorkDriveStep(
        repository=change[0],
        number=change[1],
        head=now.head or answer.reader.head,
        reason=answer.step.reason,
        owner=answer.owner,
        due=answer.step.due,
        obligation_id=answer.obligation_id,
        since=answer.reader.since,
        writer=answer.reader.writer,
    )


class HandlerWorkDriveScheduled:
    """Gate on the schedule, read the rows once, answer each change, return the run event and the list."""

    def __init__(
        self,
        *,
        gate: ScheduleGate | None = None,
        row_source: Callable[..., ProtocolLedgerRowSource] = build_row_source,
        page_source: Callable[..., ProtocolPrStatePageSource] = PAGE_SOURCE,
        open_client: Callable[[str], ProtocolProjectionClient] = OPEN_CLIENT,
        compute: ProtocolWorkDriveCompute = WORK_DRIVE_COMPUTE,
        refusals: ScheduledOverlayRefusalLatch | None = None,
        address: Mapping[str, str] | None = None,
        environ: Mapping[str, str] | None = None,
        read_workers: Callable[[Mapping[str, str] | None], Sequence[ModelHostRuns]]
        | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._gate = gate or ScheduleGate(
            NODE_NAME, model=ModelWorkDriveScheduleOverlay, environ=environ
        )
        self._row_source = row_source
        self._page_source = page_source
        self._open_client = open_client
        self._compute = compute
        self._address = address
        self._environ = environ
        self._read_workers = read_workers or self._read_lab_hosts
        self._clock = clock
        self._refusals = refusals or ScheduledOverlayRefusalLatch(NODE_NAME)

    def _read_lab_hosts(
        self, environ: Mapping[str, str] | None
    ) -> tuple[ModelHostRuns, ...]:
        """The live lane runs of each lab host that can hold a lane, read the way the fill tick reads them."""
        try:
            table = HOST_TABLE_SOURCE(environ)
        except HOST_TABLE_ERROR:
            return ()
        declared = ModelLaneRunsSettings.model_validate(
            CONTRACT_SECTION("node_lane_fill_tick_effect", "lane_runs")
        )
        rows = tuple(
            ModelLaneHost(name=row.name, targets=(row.target, *row.fallback_targets))
            for row in table.hosts
            if row.available and not row.local
        )
        if not rows:
            return ()
        request: dict[str, object] = {
            "runs": [],
            "runs_dir": declared.runs_dir,
            "transcripts_dir": declared.transcripts_dir,
            "roots": [],
            "git_timeout_s": declared.bounds.git_timeout_s,
        }
        with ThreadPoolExecutor(len(rows)) as pool:
            return tuple(
                pool.map(lambda row: read_host(row, request, declared.bounds), rows)
            )

    def _read_page(self) -> ModelPrStateProjectionPage | ModelPrStateProjectionRefusal:
        """One page of the change state exposure, or the refusal that names why there is none."""
        try:
            url = load_store_setting(
                PR_STATE_READ_NODE,
                ModelPrStateReadOverlay,
                self._environ,
                explicit=self._address,
            ).projection_api_url
        except _ADDRESS_ERRORS:
            return ModelPrStateProjectionRefusal(
                status_code=0, error="projection_address_unread"
            )
        client = self._open_client(url)
        try:
            topic = load_pr_state_read_policy().projection_topic
            return (
                self._page_source(client)
                .handle(ModelPrStatePageRequest(topic=topic))
                .result
            )
        finally:
            client.close()

    def _event(
        self,
        request: ModelRuntimeTick,
        outcome: Literal["completed", "failed"],
        detail: str,
    ) -> ModelScheduleRunEvent:
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=self._clock(),
            outcome=outcome,
            detail=detail,
        )

    def handle(
        self, request: ModelRuntimeTick
    ) -> (
        tuple[ModelScheduleRunEvent | ModelWorkDriveSteps, ...]
        | ModelScheduleRunEvent
        | None
    ):
        try:
            overlay = self._gate.declaration()
            if not isinstance(overlay, ModelWorkDriveScheduleOverlay):
                raise NodeOverlayNotFoundError(
                    f"{NODE_NAME}: the overlay is not a work drive schedule overlay"
                )
        except SETTINGS_UNLOADABLE_ERRORS as exc:
            self._refusals.refuse(exc)
            return None
        self._refusals.recovered()
        now = request.now.astimezone(UTC)
        if not self._gate.due(now):
            return None
        self._gate.mark(now)
        since = now - timedelta(seconds=overlay.window_seconds)
        queries = tuple(
            ModelLedgerQuery(
                since=since,
                until=now,
                row_type=row_type,
                correlation_id=str(request.correlation_id),
            )
            for row_type in _ROW_TYPES
        )
        try:
            ledger = self._row_source(overlay.ledger_read, self._environ)
        except LedgerRouteError:
            return self._event(
                request, "failed", "unread: the ledger route is not bound"
            )
        reads: tuple[ModelLedgerRead, ...] = read_queries(ledger, queries)
        claims, ends, holds, releases = reads
        if error := claims.error or ends.error:
            return self._event(request, "failed", f"unread: {error}")
        holds_unread = holds.error or releases.error
        rows = (*claims.rows, *ends.rows)
        terminal_stamp = _terminal_stamps(rows)
        if any(
            row.row_type == "CLAIM"
            and row.cells.get("run")
            and not _ended(row, terminal_stamp)
            for row in claims.rows
        ):
            hosts = tuple(self._read_workers(self._environ))
        else:
            hosts = ()
        running = frozenset(run for h in hosts for run in h.live)
        answered = frozenset(h.host for h in hosts if not h.unread)
        page = self._read_page()
        counts: Counter[str] = Counter()
        listed: list[ModelWorkDriveStep] = []
        by_change, unread_changes = _rows_by_change(
            rows, overlay.repositories, running, answered
        )
        for change, work_rows in by_change.items():
            held = (
                None
                if holds_unread
                else _holds_on(change, holds.rows, releases.rows, overlay.repositories)
            )
            state = _state_of(change, page, now, held)

            asked = ModelWorkDriveComputeRequest(
                rows=tuple(work_rows),
                ended_with_draft=overlay.ended_with_draft,
                now=state,
                repository=change[0],
                number=change[1],
                generation=0,
            )
            answer = self._compute.handle(asked).answer
            if answer.step.due and change in unread_changes:
                state = state.model_copy(update={"holds": None})
                answer = self._compute.handle(
                    asked.model_copy(update={"now": state})
                ).answer
            counts[answer.step.reason] += 1
            if answer.step.reason != "no_head":
                listed.append(_listed(change, answer, state))
        listed.sort(key=lambda s: (s.since or "", s.repository, s.number))
        steps = ModelWorkDriveSteps(
            made_at=now,
            window_start=since,
            counts=dict(sorted(counts.items())),
            changes=tuple(listed),
        )
        detail = " ".join(
            (
                f"rows={len(rows)}",
                f"changes={sum(counts.values())}",
                f"listed={len(listed)}",
                f"state={page.error if isinstance(page, ModelPrStateProjectionRefusal) else 'read'}",
                f"holds={'unread' if holds_unread else 'read'}",
                f"hosts_unread={','.join(sorted(h.host for h in hosts if h.unread)) or 'none'}",
                *(f"{reason}={count}" for reason, count in sorted(counts.items())),
            )
        )
        return (self._event(request, "completed", detail), steps)

    async def handle_async(
        self, request: ModelRuntimeTick
    ) -> (
        tuple[ModelScheduleRunEvent | ModelWorkDriveSteps, ...]
        | ModelScheduleRunEvent
        | None
    ):
        """handle blocks on the record and the projection, so the runtime's loop runs it on a worker thread."""
        return await asyncio.to_thread(self.handle, request)


__all__: list[str] = ["NODE_NAME", "HandlerWorkDriveScheduled"]
