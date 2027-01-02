# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list of changes waiting for a next step, made on the runtime's tick.

handle takes the runtime tick. Every open change of the watcher state, where the overlay names one, is answered; else
the changes the window's rows name are read from the projection. A tick inside the overlay's interval returns nothing. A due tick reads the rows of the
window once, reads the state of the changes those rows name, asks node_work_drive_compute about each change and returns
the run event and the list. A page of the record that cannot be read is a failed run event that says unread, and no list
is published. A change that cannot be read is listed by name and stops no other change. Nothing is placed, marked,
merged or written. A claim holds a change only while its run has a live process on a lab host; a claim whose host could not
be read leaves a change that would otherwise be due listed as unread.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import sys
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal, cast

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolLabRunBus,
    event_type_for,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.process_environment import process_environment
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.handlers.scm.scm_cli import _open_bus
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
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
from omnimarket.models.work_drive.model_work_drive_steps import (
    READER_LANE_PREFIX,
    WRITER_LANE_PREFIX,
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
    QUEUE_NODE,
    WORK_DRIVE_COMPUTE,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.models import (
    ModelWorkDriveScheduleOverlay,
    ModelWorkDriveStep,
    ModelWorkDriveSteps,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.models.model_work_drive_reading import (
    ChangeReading,
    WatcherUnreadError,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.models.model_work_drive_schedule_overlay import (
    ModelWorkDriveHandPass,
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
_TICKET = re.compile(r"\bOMN-\d+\b")
_STATES = frozenset({"OPEN", "MERGED", "CLOSED"})
_PR_CELL = re.compile(
    r"(?:(?P<owner>[\w.-]+)/)?(?P<name>[\w.-]+)#(?P<number>[1-9][0-9]*)"
)
#: A change named inside a row's text, not starting in the middle of a longer name or path.
_CHANGE_REF = re.compile(r"(?<![\w./-])(?:[\w.-]+/)?[\w.-]+#[1-9][0-9]*")
_HEAD_CELL = re.compile(r"[0-9a-f]{7,40}")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"

Change = tuple[str, int]


def _ticket_of(title: str) -> str | None:
    found = _TICKET.search(title)
    return found[0] if found else None


def _flag(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    words = {"true": True, "false": False}
    return words.get(str(value).strip().lower())


def _required(settings: Mapping[str, Any], base: str) -> frozenset[str] | None:
    """The checks the base branch requires; None where the file did not read them."""
    branch = (settings.get("branches") or {}).get(base)
    if not isinstance(branch, Mapping) or branch.get("unread"):
        return None
    return frozenset(
        str(name)
        for name in (
            *(branch.get("contexts") or ()),
            *(branch.get("rule_contexts") or ()),
        )
    )


def _reading(record: Mapping[str, Any], settings: Mapping[str, Any]) -> ChangeReading:
    facts: Mapping[str, Any] = record.get("facts") or {}
    ci: Mapping[str, Any] = record.get("ci") or {}
    state = str(facts.get("state", "")).upper()
    head = str(facts.get("head_sha", ""))
    # A CI reading of another head says nothing about this one.
    verdict = ci.get("verdict") if str(ci.get("sha", "")) == head else None
    required = _required(settings, str(facts.get("base", "")))
    red_required = (
        tuple(str(name) for name in ci.get("red") or () if str(name) in required)
        if verdict is not None and required is not None
        else ()
    )
    return ChangeReading(
        state=state if state in _STATES else None,
        draft=_flag(facts.get("draft")),
        head=head if len(head) >= 7 else None,
        required_red=None
        if verdict is None or required is None
        else bool(red_required),
        red_contexts=red_required,
        ticket=_ticket_of(str(facts.get("title", ""))),
        author=str(facts.get("author") or "") or None,
    )


def _watcher_changes(
    path: Path,
    repositories: Sequence[str],
    now: datetime,
    max_age_seconds: int,
) -> dict[tuple[str, int], ChangeReading]:
    """Every change of ``repositories`` the file holds, keyed by the repository's full name and the number."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        tick = datetime.fromisoformat(str(document["last_tick"]).replace("Z", "+00:00"))
        records: Mapping[str, Any] = document["prs"]
        settings: Mapping[str, Any] = document.get("settings") or {}
        age = (now - tick).total_seconds()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WatcherUnreadError(f"watcher state {type(exc).__name__}") from None
    if age > max_age_seconds:
        raise WatcherUnreadError(f"watcher state is {int(age)}s old")
    full = {name.rsplit("/", 1)[-1]: name for name in repositories}
    found: dict[tuple[str, int], ChangeReading] = {}
    for key, record in records.items():
        short, _, number = key.rpartition("/")[2].partition("#")
        if short in full and number.isdigit() and isinstance(record, dict):
            found[(full[short], int(number))] = _reading(
                record, settings.get(short) or {}
            )
    return found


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


def _work_row(
    row: ModelLedgerEvidenceRow,
    *,
    lane_ended: bool = False,
    head_cell: str | None = None,
    head_unclear: bool = False,
) -> ModelWorkRow:
    """One row by its typed cells only; no word of its sentence is read."""
    head = (head_cell if head_cell is not None else row.cells.get("head", "")).lower()
    return ModelWorkRow(
        stamp=row.stamp.astimezone(UTC).strftime(_STAMP),
        row_id=row.key,
        kind=row.row_type,
        lane=row.lane or "",
        outcome=row.cells.get("outcome"),
        head=head if _HEAD_CELL.fullmatch(head) else None,
        verdict=row.cells.get("verdict"),
        lane_ended=lane_ended,
        blocker=row.cells.get("blocker"),
        needs=row.cells.get("needs"),
        head_unclear=head_unclear,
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


def _live_job_lanes(
    rows: Sequence[ModelLedgerEvidenceRow],
    running: frozenset[str],
    answered: frozenset[str],
    now: datetime,
    claim_without_run: timedelta,
) -> tuple[str, ...]:
    """The work drive's own lanes with an open CLAIM; one whose host could not be read still counts."""
    terminal_stamp = _terminal_stamps(rows)
    live: set[str] = set()
    for row in rows:
        if row.row_type != "CLAIM" or not row.lane or _ended(row, terminal_stamp):
            continue
        if not row.lane.startswith((READER_LANE_PREFIX, WRITER_LANE_PREFIX)):
            continue
        run = row.cells.get("run")
        if not run and now - row.stamp >= claim_without_run:
            continue
        if run and run not in running and row.cells.get("host") in answered:
            continue
        live.add(row.lane)
    return tuple(sorted(live))


def _last_named(
    rows: Sequence[ModelLedgerEvidenceRow], repositories: Sequence[str]
) -> dict[str, list[Change]]:
    """The change or changes each lane's newest row with a pr cell names."""
    found: dict[str, list[Change]] = {}
    for row in sorted(rows, key=lambda r: (r.stamp, r.key)):
        if row.lane and (named := _changes_named(row.cells.get("pr"), repositories)):
            found[row.lane] = named
    return found


def _head_for(row: ModelLedgerEvidenceRow, index: int) -> tuple[str, bool]:
    heads = row.cells.get("head", "").split(",")
    if len(heads) == 1:
        return (heads[0], False)
    parts = row.cells.get("pr", "").split(",")
    if len(parts) == len(heads):
        return (heads[index].strip(), False)
    return ("", True)


def _rows_by_change(
    rows: Sequence[ModelLedgerEvidenceRow],
    repositories: Sequence[str],
    running: frozenset[str],
    answered: frozenset[str],
    now: datetime,
    claim_without_run: timedelta,
) -> tuple[dict[Change, list[ModelWorkRow]], set[Change]]:
    """Each change the pr cells name, with its rows and the claims with no pr cell that hold it.

    Such a claim holds only the change its lane last named, or its ticket's sole change when the lane named none.
    """
    terminal_stamp = _terminal_stamps(rows)

    def lane_ended(row: ModelLedgerEvidenceRow) -> bool:
        if row.row_type != "CLAIM":
            return False
        if _ended(row, terminal_stamp):
            return True
        run = row.cells.get("run")
        if run:
            return run not in running
        return now - row.stamp >= claim_without_run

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
            index = next(
                i
                for i, part in enumerate(row.cells.get("pr", "").split(","))
                if change in _changes_named(part, repositories)
            )
            head_cell, head_unclear = _head_for(row, index)
            changes.setdefault(change, []).append(
                _work_row(
                    row,
                    lane_ended=lane_ended(row),
                    head_cell=head_cell,
                    head_unclear=head_unclear,
                )
            )
            if unread(row):
                unread_changes.add(change)
            if ticket := row.cells.get("ticket"):
                tickets.setdefault(ticket, set()).add(change)
        if row.row_type == "CLAIM" and not row.cells.get("pr"):
            unnamed.append(row)
    last_named = _last_named(rows, repositories)
    for row in unnamed:
        targets = last_named.get(row.lane or "", [])
        if not targets:
            # A lane that named no change holds its ticket's change only where the ticket has one.
            ticket_changes = tickets.get(row.cells.get("ticket", ""), set())
            if len(ticket_changes) == 1:
                targets = list(ticket_changes)
        for change in targets:
            changes.setdefault(change, []).append(
                _work_row(row, lane_ended=lane_ended(row))
            )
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


def _cleared_at(
    rows: Sequence[ModelLedgerEvidenceRow],
    repositories: Sequence[str],
    prefix: str,
) -> dict[Change, str]:
    """The newest stamp of a clearing row naming each change in its text, a pr cell being part of it."""
    cleared: dict[Change, str] = {}
    for row in rows:
        if not (row.lane or row.cells.get("from", "")).startswith(prefix):
            continue
        stamp = row.stamp.astimezone(UTC).strftime(_STAMP)
        for match in _CHANGE_REF.finditer(row.raw):
            # The same reading of a name as a pr cell's: a short name takes the owner the overlay gives it.
            for change in _changes_named(match[0], repositories):
                if change not in cleared or stamp > cleared[change]:
                    cleared[change] = stamp
    return cleared


def _page_reading(
    change: Change,
    page: ModelPrStateProjectionPage | ModelPrStateProjectionRefusal,
    now: datetime,
) -> tuple[ChangeReading | None, bool]:
    """The change as the page shows it, and whether that row is fresh; an absent or refused row is none."""
    matches: list[ModelPrStateRow] = []
    if isinstance(page, ModelPrStateProjectionPage):
        matches = [
            row
            for row in page.rows
            if (row.repo, row.pr_number) == change
            or (row.repo, row.pr_number) == (change[0].rsplit("/", 1)[-1], change[1])
        ]
    if not matches:
        return None, False
    row = max(matches, key=lambda candidate: candidate.observed_at)
    judgement = judge_row_freshness(row, now, load_pr_state_read_policy())
    red = row.required_verdict == "RED"
    return (
        ChangeReading(
            state=row.state.value.upper(),
            draft=row.draft,
            head=row.head_sha if len(row.head_sha) >= 7 else None,
            required_red=None if row.required_verdict == "NONE" else red,
            red_contexts=row.red_contexts if red else (),
            ticket=_ticket_of(row.title),
            author=row.author or None,
        ),
        judgement.fresh,
    )


def _state_of(
    reading: ChangeReading | None, fresh: bool, holds: tuple[str, ...] | None
) -> ModelChangeNow:
    """The change as the compute is asked about it; an unread change is not fresh."""
    if reading is None:
        return ModelChangeNow(
            state=None, draft=None, head=None, fresh=False, holds=holds
        )
    return ModelChangeNow(
        state=None if reading.state is None else EnumChangeState(reading.state),
        draft=reading.draft,
        head=reading.head,
        fresh=fresh,
        holds=holds,
        required_red=reading.required_red,
        author=reading.author,
    )


def _refusals(rows: Sequence[ModelWorkRow]) -> int:
    """How many readings among the rows refused a head."""
    return sum(1 for row in rows if row.kind == "TERMINAL" and row.verdict == "refused")


def _listed(
    change: Change,
    answer: ModelWorkDriveAnswer,
    now: ModelChangeNow,
    reading: ChangeReading | None,
    rows: Sequence[ModelWorkRow],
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
        ticket=reading.ticket if reading else None,
        red_contexts=reading.red_contexts if reading else (),
        refusals=_refusals(rows),
        named_in_rows=bool(rows),
        accepted_head=answer.accepted_head,
        blocker=answer.blocker,
    )


def _step_line(step: ModelWorkDriveStep) -> str:
    """One change as one line; nothing in it depends on the host or the minute of the pass."""
    return " ".join(
        (
            f"{step.repository.rsplit('/', 1)[-1]}#{step.number}",
            f"head={(step.head or '-')[:8]}",
            f"reason={step.reason}",
            f"owner={step.owner}",
            f"due={'yes' if step.due else 'no'}",
            f"worked={'yes' if step.named_in_rows else 'no'}",
            f"ticket={step.ticket or '-'}",
            f"writer={step.writer or '-'}",
            f"since={step.since or '-'}",
            *((f"accepted={step.accepted_head[:8]}",) if step.accepted_head else ()),
        )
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
        prefix = cast("Mapping[str, str]", CONTRACT_SECTION(NODE_NAME, "blocked"))[
            "clearing_lane_prefix"
        ]
        queries = (
            *queries,
            *(
                ModelLedgerQuery(
                    since=since,
                    until=now,
                    row_type=row_type,
                    correlation_id=str(request.correlation_id),
                    term=prefix,
                )
                for row_type in ("MSG", "RULING", "STATUS")
            ),
        )
        reads: tuple[ModelLedgerRead, ...] = read_queries(ledger, queries)
        claims, ends, holds, releases, msgs, rulings, statuses = reads
        if error := (
            claims.error or ends.error or msgs.error or rulings.error or statuses.error
        ):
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
        readings: dict[Change, ChangeReading] = {}
        page: ModelPrStateProjectionPage | ModelPrStateProjectionRefusal | None = None
        watcher = ""
        if overlay.watcher_state_env:
            environ = (
                self._environ if self._environ is not None else process_environment()
            )
            watcher = environ.get(overlay.watcher_state_env, "").strip()
        if watcher:
            try:
                readings = _watcher_changes(
                    Path(watcher),
                    overlay.repositories,
                    now,
                    overlay.watcher_max_age_seconds or 0,
                )
            except WatcherUnreadError as exc:
                return self._event(request, "failed", f"unread: {exc}")
        else:
            page = self._read_page()
        counts: Counter[str] = Counter()
        listed: list[ModelWorkDriveStep] = []
        blocked: list[ModelWorkDriveStep] = []
        claim_without_run = timedelta(
            seconds=overlay.claim_without_run_seconds
            or cast("Mapping[str, int]", CONTRACT_SECTION(NODE_NAME, "claims"))[
                "claim_without_run_seconds"
            ]
        )
        by_change, unread_changes = _rows_by_change(
            rows,
            overlay.repositories,
            running,
            answered,
            now,
            claim_without_run,
        )
        cleared = _cleared_at(
            (*msgs.rows, *rulings.rows, *statuses.rows),
            overlay.repositories,
            prefix,
        )
        # Every open change gets an answer, not only those a row of the window names.
        for change, seen in readings.items():
            if seen.state == "OPEN":
                by_change.setdefault(change, [])
        for change, work_rows in by_change.items():
            held = (
                None
                if holds_unread
                else _holds_on(change, holds.rows, releases.rows, overlay.repositories)
            )
            if page is None:
                reading, fresh = readings.get(change), True
            else:
                reading, fresh = _page_reading(change, page, now)
            state = _state_of(reading, fresh, held)

            asked = ModelWorkDriveComputeRequest(
                rows=tuple(work_rows),
                ended_with_draft=overlay.ended_with_draft,
                now=state,
                repository=change[0],
                number=change[1],
                generation=0,
                planned_authors=overlay.planned_authors,
                left_out_repositories=overlay.left_out_repositories,
                left_out_changes=overlay.left_out_changes,
                accepted_heads=overlay.accepted_heads,
                block_cleared_at=cleared.get(change),
            )
            answer = self._compute.handle(asked).answer
            if answer.step.due and change in unread_changes:
                state = state.model_copy(update={"holds": None})
                answer = self._compute.handle(
                    asked.model_copy(update={"now": state})
                ).answer
            counts[answer.step.reason] += 1
            if answer.step.reason != "no_head":
                (blocked if answer.step.reason == "writer_blocked" else listed).append(
                    _listed(change, answer, state, reading, work_rows)
                )
        for entries in (listed, blocked):
            entries.sort(key=lambda s: (s.since or "", s.repository, s.number))
        steps = ModelWorkDriveSteps(
            made_at=now,
            window_start=since,
            counts=dict(sorted(counts.items())),
            changes=tuple(listed),
            blocked=tuple(blocked),
            placing=overlay.placing,
            max_lines_per_pass=overlay.max_lines_per_pass,
            max_jobs_alive=overlay.max_jobs_alive,
            live_job_lanes=_live_job_lanes(
                rows,
                running,
                answered,
                now,
                claim_without_run,
            ),
            last_try_backend_id=overlay.last_try_backend_id,
        )
        detail = " ".join(
            (
                f"rows={len(rows)}",
                f"changes={sum(counts.values())}",
                f"listed={len(listed)}",
                f"blocked={len(blocked)}",
                f"state={page.error if isinstance(page, ModelPrStateProjectionRefusal) else 'watcher' if page is None else 'read'}",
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


def _open_lane_bus(
    bus_lane: str,
) -> contextlib.AbstractAsyncContextManager[ProtocolLabRunBus]:
    """The kafka bus of ``bus_lane``, opened the way ``onex delegate`` publishes."""
    return _open_bus(
        {
            "bus": "kafka",
            "bus_lane": bus_lane,
            "kafka_bootstrap": None,
            "omnibase_path": None,
        }
    )


OPEN_BUS: Final = _open_lane_bus


def delegation_command_topic() -> str:
    """The delegation command topic, as the queue node's contract declares it."""
    published = cast(
        "list[dict[str, str]]",
        CONTRACT_SECTION("node_work_drive_queue_effect", "published_events"),
    )
    return next(
        str(entry["topic"])
        for entry in published
        if entry["event_type"] == "ModelPlannerDelegationRequest"
    )


async def _place_by_hand(steps: ModelWorkDriveSteps, bus_lane: str) -> str:
    """Send the due jobs of a hand pass; the bus is opened first, so a bus that cannot be opened records no job."""
    async with OPEN_BUS(bus_lane) as bus:
        answered = await asyncio.to_thread(QUEUE_NODE().handle, steps)
        parts = answered if isinstance(answered, tuple) else (answered,)
        topic = delegation_command_topic()
        for request in parts:
            if not isinstance(request, ModelDelegateSkillRequest):
                continue
            envelope = ModelEventEnvelope[dict[str, object]](
                payload=request.model_dump(mode="json"),
                correlation_id=request.correlation_id,
                event_type=event_type_for(topic),
            )
            await bus.publish(
                topic,
                str(request.correlation_id).encode("utf-8"),
                envelope.model_dump_json().encode("utf-8"),
            )
    return str(parts[-1].model_dump_json())


def _run_by_hand(argv: Sequence[str]) -> int:
    """One pass by hand: print every change with its next step and why. Reads only, unless ``--place`` is given.

    ``--place`` hands the list to node_work_drive_queue_effect, which sends delegation requests only while the
    record's placing switch is on; ``--bus-lane`` names the bus they are published on. Without ``--overlay`` the schedule's record in the settings store is read.
    """
    parser = argparse.ArgumentParser(description="One work drive pass by hand.")
    parser.add_argument("--overlay", type=Path, help="The schedule record as JSON.")
    parser.add_argument("--projection-url", help="Read change state from this address.")
    parser.add_argument("--due-only", action="store_true", help="Print due steps only.")
    parser.add_argument("--place", action="store_true", help="Send the due jobs.")
    parser.add_argument("--bus-lane", help="The bus lane the sent jobs go out on.")
    args = parser.parse_args(argv)
    if args.place and not args.bus_lane:
        sys.stdout.write(
            "not placed: --place needs --bus-lane to publish its jobs on\n"
        )
        return 1

    declaration = (
        ModelWorkDriveScheduleOverlay.model_validate(
            json.loads(args.overlay.read_text(encoding="utf-8"))
        )
        if args.overlay
        else None
    )
    scheduled = HandlerWorkDriveScheduled(
        gate=ScheduleGate(
            NODE_NAME,
            declaration=declaration,
            model=ModelWorkDriveScheduleOverlay,
        ),
        address={"projection_api_url": args.projection_url}
        if args.projection_url
        else None,
    )
    now = datetime.now(UTC)
    answered = scheduled.handle(
        ModelRuntimeTick(
            now=now,
            tick_id=uuid.uuid4(),
            sequence_number=1,
            scheduled_at=now,
            scheduler_id="hand",
            tick_interval_ms=ModelWorkDriveHandPass.model_validate(
                CONTRACT_SECTION(NODE_NAME, "hand_pass")
            ).tick_interval_ms,
            correlation_id=uuid.uuid4(),
        )
    )
    items = answered if isinstance(answered, tuple) else (answered,)
    event = next((i for i in items if isinstance(i, ModelScheduleRunEvent)), None)
    steps = next((i for i in items if isinstance(i, ModelWorkDriveSteps)), None)
    if event is None or steps is None:
        detail = event.detail if event else "the schedule record is unread"
        sys.stdout.write(f"no list: {detail}\n")
        return 1
    out = [f"made_at={steps.made_at.isoformat()} {event.detail}"]
    out += [
        _step_line(step)
        for step in sorted(steps.changes, key=lambda s: (s.repository, s.number))
        if step.due or not args.due_only
    ]
    out += [
        f"blocked {_step_line(step)} blocker={step.blocker or 'unnamed'}"
        for step in sorted(steps.blocked, key=lambda s: (s.repository, s.number))
    ]
    if args.place:
        out.append(asyncio.run(_place_by_hand(steps, args.bus_lane)))
    sys.stdout.write("\n".join(out) + "\n")
    return 0


__all__: list[str] = ["NODE_NAME", "HandlerWorkDriveScheduled"]

if __name__ == "__main__":
    raise SystemExit(_run_by_hand(sys.argv[1:]))
