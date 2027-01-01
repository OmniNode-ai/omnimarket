# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list of changes waiting for a next step, made on the runtime's tick.

handle takes the runtime tick. A tick inside the overlay's interval returns nothing. A due tick reads the rows of the
window once, reads the state of the changes those rows name, asks node_work_drive_compute about each change and returns
the run event and the list. A page of the record that cannot be read is a failed run event that says unread, and no list
is published. A change that cannot be read is listed by name and stops no other change. Nothing is placed, marked,
merged or written. A claim holds a change until its lane writes an end row.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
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


def _work_row(row: ModelLedgerEvidenceRow, *, lane_ended: bool) -> ModelWorkRow:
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


def _terminal_stamps(
    rows: Sequence[ModelLedgerEvidenceRow],
) -> dict[str | None, datetime]:
    terminal_stamp: dict[str | None, datetime] = {}
    for row in rows:
        if row.row_type == "TERMINAL" and row.lane:
            terminal_stamp[row.lane] = max(
                row.stamp, terminal_stamp.get(row.lane, row.stamp)
            )
    return terminal_stamp


def _ended(
    row: ModelLedgerEvidenceRow, terminal_stamp: dict[str | None, datetime]
) -> bool:
    """Whether the row's lane wrote an end at or after it; the compute asks this of claims only."""
    latest = terminal_stamp.get(row.lane)
    return latest is not None and row.stamp <= latest


def _rows_by_change(
    rows: Sequence[ModelLedgerEvidenceRow],
    repositories: Sequence[str],
) -> dict[Change, list[ModelWorkRow]]:
    """Each change the pr cells name, with its rows and the claims that name only its ticket."""
    terminal_stamp = _terminal_stamps(rows)
    changes: dict[Change, list[ModelWorkRow]] = {}
    tickets: dict[str, set[Change]] = {}
    unnamed: list[ModelLedgerEvidenceRow] = []
    for row in rows:
        named = _changes_named(row.cells.get("pr"), repositories)
        for change in named:
            changes.setdefault(change, []).append(
                _work_row(row, lane_ended=_ended(row, terminal_stamp))
            )
            if ticket := row.cells.get("ticket"):
                tickets.setdefault(ticket, set()).add(change)
        if row.row_type == "CLAIM" and not row.cells.get("pr"):
            unnamed.append(row)
    for row in unnamed:
        for change in tickets.get(row.cells.get("ticket", ""), ()):
            changes[change].append(
                _work_row(row, lane_ended=_ended(row, terminal_stamp))
            )
    return changes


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
        self._clock = clock
        self._refusals = refusals or ScheduledOverlayRefusalLatch(NODE_NAME)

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
        page = self._read_page()
        counts: Counter[str] = Counter()
        listed: list[ModelWorkDriveStep] = []
        for change, work_rows in _rows_by_change(rows, overlay.repositories).items():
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
