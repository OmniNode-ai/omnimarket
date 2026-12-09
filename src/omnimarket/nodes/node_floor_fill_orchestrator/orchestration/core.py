# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""FloorFillOrchestrator: the one writer of every floor lane (plan T13).

The one rule is the state row, not a lock. There is one row per ``floor_fill.scope`` and every write
of it is conditional on the stored ``seq`` and made before any intent it authorises is issued. A write
whose version is stale ends the command ``FAILED`` with ``STALE-STATE``: nothing is started from the
write that failed, and the answer lists the starts earlier writes of the same command had committed.
A row that cannot be read or parsed makes the command send nothing, write nothing and answer ``FAILED``
with ``UNKNOWN fill-state:<cause>``; it is never read as empty.

A pass (``tick``) is S0 to S6:

S0 read the row (no row is not an unreadable row); S1 read the facts through the seams; S2 resolve every
RESERVED and SENT entry by the reducer's rules 2 to 4; S3 stop when a source could not be read (nothing is
sent); S4 decide (the brake and the stop signal choose nothing before any Linear call); S5 walk each line's
candidates, mint if needed, reserve (a write) and then start; S6 recompute the verdicts from the resulting
row, render the lines and store the answer.

The orchestrator does no I/O itself: the floor, plan texts, brake and stop signals come through the fact
source, the ledger through the ledger seam, the pool through the pool seam, the tickets and the process
start through their effect seams.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from datetime import datetime, timedelta

from pydantic import ValidationError

from omnimarket.models.floor_fill import (
    EnumFloorFillDropReason,
    EnumFloorFillEntryState,
    EnumFloorFillLinesEntryState,
    EnumFloorFillLinesStartKind,
    EnumFloorFillLinesVerdict,
    ModelFloorEntryTicketVerdict,
    ModelFloorFillCandidatesRequest,
    ModelFloorFillCandidatesResult,
    ModelFloorFillEntry,
    ModelFloorFillLine,
    ModelFloorFillLinesEntry,
    ModelFloorFillLinesLine,
    ModelFloorFillLinesRequest,
    ModelFloorFillLinesStartResult,
    ModelFloorFillLinesUntickable,
    ModelFloorFillObservation,
    ModelFloorFillReduceInput,
    ModelFloorFillReduceOutput,
    ModelFloorFillReservedChecked,
    ModelFloorFillReserveRequested,
    ModelFloorFillSentChecked,
    ModelFloorFillStartFailed,
    ModelFloorFillState,
    ModelFloorFillStateEntry,
    ModelFloorFillStopped,
    ModelFloorFillTicketStored,
    ModelFloorRecordRead,
    ModelFloorTaskPayloadVerdict,
    ModelStoppedLaneReport,
    line_and_task,
)
from omnimarket.nodes.node_floor_fill_candidates_compute.handlers.handler_floor_fill_candidates import (
    HandlerFloorFillCandidates,
)
from omnimarket.nodes.node_floor_fill_lines_compute.handlers.handler_floor_fill_lines import (
    HandlerFloorFillLines,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models import (
    EXIT_CODE_BY_STATUS,
    EnumFloorFillCommand,
    EnumFloorFillStatus,
    ModelFloorFillAnswer,
    ModelFloorFillConfig,
    ModelFloorFillKeyResult,
    ModelFloorFillStoredAnswer,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_config import (
    BRIEF_PLACEHOLDER,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ENV_ATTEMPT,
    ENV_KEY,
    ENV_TICKET,
    FloorFillUnreadableError,
    ModelLaneStartSpec,
    ProtocolFactSource,
    ProtocolFloorBriefs,
    ProtocolFloorClock,
    ProtocolFloorLedger,
    ProtocolFloorPool,
    ProtocolFloorStateStore,
    ProtocolFloorTickets,
    ProtocolLaneProcessRunner,
)
from omnimarket.nodes.node_floor_fill_reducer.handlers.handler_floor_fill_reducer import (
    HandlerFloorFillReducer,
)

# The class a floor task is sent as: the name the open-count brake and the stop signal answer to.
FLOOR_TASK_CLASS = "floor-task"
ANSWER_ROW_SUFFIX = ":answer"
# The reducer holds only ``floor:<line_id>:<task_id>`` keys, so a stopped candidate the compute keys ``stopped:<lane>``
# is held in the state row as ``floor:stopped:<lane>`` (line id ``stopped``, task id the stopped lane).
STOPPED_LINE_ID = "stopped"
STOPPED_COMPUTE_PREFIX = "stopped:"
STOPPED_STATE_PREFIX = "floor:stopped:"
LINE_STALE_STATE = "STALE-STATE"
SOURCES_UNREAD_ORDER = ("floor", "pool", "brake", "stop-signal", "ledger")


class StaleStateError(Exception):
    """A conditional write found a version other than the one this command read."""


class _Pass:
    """The mutable record of one command: the row as this command last wrote or read it, and what it did."""

    def __init__(self, state: ModelFloorFillState, now: datetime) -> None:
        self.state = state
        self.now = now
        self.writes = 0
        self.results: list[ModelFloorFillKeyResult] = []
        self.unread: list[str] = []
        self.ledger_unread = False
        self.free_slots = 0
        # False until this pass's pool read returned a count; a failed read leaves the slots unseen, never 0.
        self.free_slots_read = False
        self.started = 0
        # Reservations of earlier commands whose CLAIM is not on the ledger yet: lanes the pool read cannot show yet.
        self.outstanding = 0
        self.ticket_verdicts: dict[str, ModelFloorEntryTicketVerdict] = {}
        self.landing_only = False
        self.stop_cause: str | None = None
        self.cancelled: threading.Event | None = None
        # The previous reports of the floor record's stopped lanes, and the lanes whose report could not be read.
        self.reports: tuple[ModelStoppedLaneReport, ...] = ()
        self.report_unread: dict[str, str] = {}

    def check_cancelled(self) -> None:
        """Stop the pass at an effect boundary once the caller has given up on it."""
        if self.cancelled is not None and self.cancelled.is_set():
            raise FloorFillUnreadableError("command-timed-out")


def _line_of(key: str) -> str:
    return line_and_task(key)[0]


def _task_of(key: str) -> str:
    return line_and_task(key)[1]


def _state_key_of_stopped(candidate_key: str) -> str:
    return STOPPED_STATE_PREFIX + candidate_key.removeprefix(STOPPED_COMPUTE_PREFIX)


def _compute_key_of(state_key: str) -> str:
    """The key the candidates compute reads a state entry under (``stopped:<lane>`` for a stopped entry)."""
    if state_key.startswith(STOPPED_STATE_PREFIX):
        return STOPPED_COMPUTE_PREFIX + state_key.removeprefix(STOPPED_STATE_PREFIX)
    return state_key


def _fill(argv: tuple[str, ...], values: Mapping[str, str]) -> tuple[str, ...]:
    out = []
    for element in argv:
        for name, value in values.items():
            element = element.replace("{" + name + "}", value)
        out.append(element)
    return tuple(out)


def _entry_moment(entry: ModelFloorFillEntry) -> datetime:
    """The moment an entry waits from: its reservation, or its send once it is SENT."""
    moment = (
        entry.reserved_at
        if entry.state is EnumFloorFillEntryState.RESERVED
        else entry.sent_at
    )
    if moment is None:
        raise ValueError(f"floor fill entry {entry.key} has no moment to wait from")
    return moment


class FloorFillOrchestrator:
    """Runs ``tick``, ``send_key``, ``inspect`` and ``lines`` against injected seams."""

    def __init__(
        self,
        *,
        config: ModelFloorFillConfig,
        store: ProtocolFloorStateStore,
        facts: ProtocolFactSource,
        pool: ProtocolFloorPool,
        ledger: ProtocolFloorLedger,
        tickets: ProtocolFloorTickets,
        runner: ProtocolLaneProcessRunner,
        briefs: ProtocolFloorBriefs,
        clock: ProtocolFloorClock,
        candidates: HandlerFloorFillCandidates,
        reducer: HandlerFloorFillReducer,
        lines: HandlerFloorFillLines,
    ) -> None:
        self._config = config
        self._store = store
        self._facts = facts
        self._pool = pool
        self._ledger = ledger
        self._tickets = tickets
        self._runner = runner
        self._briefs = briefs
        self._clock = clock
        self._candidates = candidates
        self._reducer = reducer
        self._lines = lines

    def unbound_seams(self) -> tuple[str, ...]:
        """The seams still bound to a stand-in that answers ``unbound``; a live profile that can ship has none."""
        names = [
            name
            for name, seam in (("pool", self._pool), ("tickets", self._tickets))
            if getattr(seam, "unbound", False)
        ]
        names.extend(getattr(self._facts, "unbound_seams", tuple)())
        return tuple(names)

    # ------------------------------------------------------------------ commands

    def run(
        self,
        command: EnumFloorFillCommand,
        key: str | None = None,
        cancelled: threading.Event | None = None,
    ) -> ModelFloorFillAnswer:
        """Run one command; every outcome is a typed answer, never an exception.

        ``cancelled`` is set by a caller whose command timeout has passed: the pass stops before its next mint, state
        write or lane start, and never authorizes one after that. Lanes already detached are left as they are.
        """
        try:
            if command is EnumFloorFillCommand.LINES:
                return self._lines_command()
            if command is EnumFloorFillCommand.INSPECT:
                return self._inspect()
            if command is EnumFloorFillCommand.SEND_KEY:
                if not key:
                    return self._failed(command, "UNKNOWN fill-state:no-key")
                return self._pass(command, key, cancelled)
            return self._pass(command, None, cancelled)
        except FloorFillUnreadableError as error:
            return self._failed(command, f"UNKNOWN fill-state:{error.cause}")

    # ------------------------------------------------------------------ the pass

    def _pass(
        self,
        command: EnumFloorFillCommand,
        only_key: str | None,
        cancelled: threading.Event | None = None,
    ) -> ModelFloorFillAnswer:
        # S0
        state = self._read_state()
        ctx = _Pass(state, self._clock.now())
        ctx.cancelled = cancelled
        try:
            # S1
            floor_text = self._read_facts(ctx)
            # S2
            self._resolve(ctx)
            ctx.outstanding = sum(
                1
                for e in ctx.state.entries.values()
                if e.state is EnumFloorFillEntryState.RESERVED
            )
            plan_texts = self._plan_texts(ctx, floor_text)
            ctx.reports = self._stopped_reports(ctx, floor_text)
            floor_unread = self._floor_unread(ctx, floor_text)
            if floor_unread is not None:
                ctx.unread.append(f"floor:{floor_unread}")
            # S3
            if self._stopped_at_s3(ctx):
                return self._finish(command, ctx, hold="none", floor=None)
            assert floor_text is not None
            # S4
            hold = self._hold(ctx)
            payloads = tuple(self._tickets.payload_verdicts(floor_text, plan_texts))
            if hold == "none":
                ctx.ticket_verdicts = self._entry_ticket_verdicts(ctx)
            verdicts = self._verdicts(ctx, floor_text, payloads)
            # S5
            if hold == "none":
                self._send(ctx, verdicts, only_key)
                verdicts = self._verdicts(ctx, floor_text, payloads)
            elif only_key is not None:
                self._refuse(ctx, only_key, f"held:{hold}")
            return self._finish(command, ctx, hold=hold, floor=verdicts)
        except StaleStateError:
            return self._record_started(command, ctx, self._stale(command, ctx))
        except FloorFillUnreadableError as error:
            # A store failure after the pass began keeps what the earlier writes committed and the last sequence that landed.
            return self._record_started(
                command,
                ctx,
                self._failed(
                    command,
                    f"UNKNOWN fill-state:{error.cause}",
                    ModelFloorFillAnswer(
                        command=command,
                        status=EnumFloorFillStatus.FAILED,
                        key_results=tuple(ctx.results),
                        exit_code=EXIT_CODE_BY_STATUS[EnumFloorFillStatus.FAILED],
                        state_seq=ctx.state.seq,
                        observed_at=ctx.now,
                    ),
                ),
            )

    def _record_started(
        self, command: EnumFloorFillCommand, ctx: _Pass, failed: ModelFloorFillAnswer
    ) -> ModelFloorFillAnswer:
        """A tick that did not complete after it started lanes still stores its answer, so the run is never unseen.

        The stored answer carries ``lanes_started``; a reader that keeps the runs (the alarm check) would otherwise see a
        gap in ``seq`` where lanes were sent. The write is the same conditional one as a completed pass, and its refusal
        (a newer answer already stored) leaves the failed answer as it was.
        """
        if command is EnumFloorFillCommand.TICK and any(
            r.kind == "started" for r in ctx.results
        ):
            return self._publish(ctx, failed)
        return failed

    # S0

    def _read_state(self) -> ModelFloorFillState:
        read = self._store.load(self._config.scope)
        return self._decode_state(read.payload, read.version)

    @staticmethod
    def _decode_state(payload: str | None, version: int) -> ModelFloorFillState:
        if payload is None:
            return ModelFloorFillState()
        try:
            state = ModelFloorFillState.model_validate_json(payload)
        except (ValidationError, ValueError) as error:
            raise FloorFillUnreadableError("unparseable") from error
        if state.seq != version:
            raise FloorFillUnreadableError("seq-mismatch")
        return state

    # S1

    def _read_facts(self, ctx: _Pass) -> str | None:
        floor_text: str | None = None
        try:
            floor_text = self._facts.read_floor(self._config.url)
        except Exception as error:
            ctx.unread.append(f"floor:{_cause(error)}")
        try:
            ctx.free_slots = self._pool.free_slots()
            ctx.free_slots_read = True
        except Exception as error:
            ctx.unread.append(f"pool:{_cause(error)}")
        try:
            ctx.landing_only = self._facts.landing_only()
        except Exception as error:
            ctx.unread.append(f"brake:{_cause(error)}")
        try:
            ctx.stop_cause = self._facts.stop_refuses(FLOOR_TASK_CLASS)
        except Exception as error:
            ctx.unread.append(f"stop-signal:{_cause(error)}")
        return floor_text

    def _plan_texts(self, ctx: _Pass, floor_text: str | None) -> dict[str, str | None]:
        if floor_text is None:
            return {}
        try:
            record = ModelFloorRecordRead.model_validate_json(floor_text)
        except (ValidationError, ValueError):
            return {}
        texts: dict[str, str | None] = {}
        for line in record.lines:
            try:
                texts[line.line_id] = self._facts.read_plan(
                    self._config.plans_root, line.line_id
                )
            except Exception:
                texts[line.line_id] = None
        return texts

    def _stopped_reports(
        self, ctx: _Pass, floor_text: str | None
    ) -> tuple[ModelStoppedLaneReport, ...]:
        """The previous report text of each stopped lane of the record; one that cannot be read is named, not read as empty."""
        if floor_text is None:
            return ()
        try:
            record = ModelFloorRecordRead.model_validate_json(floor_text)
        except (ValidationError, ValueError):
            return ()
        reports: list[ModelStoppedLaneReport] = []
        for entry in record.floor.stopped:
            if not entry.report_path:
                continue
            try:
                text = self._briefs.report_text(entry.report_path)
            except Exception as error:
                ctx.report_unread[entry.lane] = _cause(error)
                continue
            if text is not None:
                reports.append(ModelStoppedLaneReport(lane=entry.lane, text=text))
        return tuple(reports)

    def _floor_unread(self, ctx: _Pass, floor_text: str | None) -> str | None:
        """The cause a floor that was read cannot be trusted (absent, malformed, old), else None."""
        if floor_text is None:
            return None  # already recorded as unread by S1
        result = self._candidates.handle(
            self._candidates_request(ctx, floor_text, (), ())
        )
        return result.unread_cause if result.verdict == "FLOOR-UNREAD" else None

    # S2

    def _resolve(self, ctx: _Pass) -> None:
        """Resolve every RESERVED and SENT entry; an unreadable ledger resolves nothing."""
        pending = [
            e
            for e in ctx.state.entries.values()
            if e.state is not EnumFloorFillEntryState.NONE
        ]
        if not pending:
            return
        answers: dict[str, bool] = {}
        try:
            for entry in pending:
                assert entry.lane is not None
                if entry.state is EnumFloorFillEntryState.RESERVED:
                    answers[entry.key] = self._ledger.claim_found(entry.lane, entry.key)
                else:
                    answers[entry.key] = self._ledger.lane_ended(entry.lane)
        except Exception as error:
            ctx.ledger_unread = True
            ctx.unread.append(f"ledger:{_cause(error)}")
            return
        for entry in pending:
            assert entry.lane is not None
            obs: ModelFloorFillObservation
            if entry.state is EnumFloorFillEntryState.RESERVED:
                obs = ModelFloorFillReservedChecked(
                    key=entry.key,
                    attempt=entry.attempt,
                    lane=entry.lane,
                    claim_found=answers[entry.key],
                    reserved_timeout_seconds=self._config.reserved_timeout_seconds,
                    now=ctx.now,
                )
            else:
                obs = ModelFloorFillSentChecked(
                    key=entry.key,
                    attempt=entry.attempt,
                    lane=entry.lane,
                    lane_ended=answers[entry.key],
                    sent_window_minutes=self._config.sent_window_minutes,
                    now=ctx.now,
                )
            out = self._reduce(ctx.state, obs)
            # Write the row only when a resolution changed it.
            if out.dropped_reason is None and out.state.entries != ctx.state.entries:
                self._write(ctx, out.state)

    # S3

    def _stopped_at_s3(self, ctx: _Pass) -> bool:
        return bool(ctx.unread)

    # S4

    def _hold(self, ctx: _Pass) -> str:
        if ctx.landing_only:
            return "open-count"
        if ctx.stop_cause is not None:
            return f"stop-signal:{ctx.stop_cause}"
        return "none"

    def _entry_ticket_verdicts(
        self, ctx: _Pass
    ) -> dict[str, ModelFloorEntryTicketVerdict]:
        held = {
            e.key: e.ticket
            for e in ctx.state.entries.values()
            if e.ticket is not None and e.state is EnumFloorFillEntryState.NONE
        }
        if not held:
            return {}
        return {
            f"floor:{v.line_id}:{v.task_id}": v
            for v in self._tickets.entry_ticket_verdicts(held)
        }

    def _candidates_request(
        self,
        ctx: _Pass,
        floor_text: str,
        payloads: tuple[ModelFloorTaskPayloadVerdict, ...],
        ticket_verdicts: tuple[ModelFloorEntryTicketVerdict, ...],
    ) -> ModelFloorFillCandidatesRequest:
        entries = tuple(
            ModelFloorFillStateEntry(
                key=_compute_key_of(e.key),
                status=e.state.value,
                at=_entry_moment(e).isoformat(),
                ended=e.ended,
            )
            for e in ctx.state.entries.values()
            if e.state is not EnumFloorFillEntryState.NONE
        )
        return ModelFloorFillCandidatesRequest(
            now=ctx.now.isoformat(),
            floor_record=floor_text,
            max_age_minutes=self._config.max_age_minutes,
            max_fill_lanes_per_line=self._config.max_fill_lanes_per_line,
            sent_window_minutes=self._config.sent_window_minutes,
            stopped_max_lanes=self._config.stopped_max_lanes,
            stopped_report_chars=self._config.stopped_report_chars,
            stopped_continue_rule=self._config.stopped_continue_rule,
            payload_verdicts=payloads,
            start_criteria=tuple(self._tickets.start_criteria(floor_text)),
            ticket_verdicts=ticket_verdicts,
            entries=entries,
            reports=ctx.reports,
        )

    def _verdicts(
        self,
        ctx: _Pass,
        floor_text: str,
        payloads: tuple[ModelFloorTaskPayloadVerdict, ...],
    ) -> ModelFloorFillCandidatesResult:
        known = dict(ctx.ticket_verdicts)
        for entry in ctx.state.entries.values():
            if entry.ticket is not None and entry.key not in known:
                line_id, task_id = line_and_task(entry.key)
                known[entry.key] = ModelFloorEntryTicketVerdict(
                    line_id=line_id,
                    task_id=task_id,
                    status="usable",
                    ticket=entry.ticket,
                )
        return self._candidates.handle(
            self._candidates_request(ctx, floor_text, payloads, tuple(known.values()))
        )

    # S5

    def _send(
        self,
        ctx: _Pass,
        verdicts: ModelFloorFillCandidatesResult,
        only_key: str | None,
    ) -> None:
        if only_key is not None:
            self._send_one(ctx, verdicts, only_key)
            return
        if self._send_stopped(ctx, verdicts):
            return
        for line in verdicts.lines:
            if line.verdict not in ("STARTABLE", "NEEDS-TICKET"):
                continue
            for candidate in line.candidates:
                if ctx.started >= ctx.free_slots:
                    return
                outcome = self._start_candidate(
                    ctx, candidate.key, candidate.verdict, candidate.ticket
                )
                if outcome in ("line-full", "start-failed"):
                    # A failed start ends the line's walk: the cause is the runner's, not the task's.
                    break
                if outcome == "no-slot":
                    return

    def _send_stopped(
        self, ctx: _Pass, verdicts: ModelFloorFillCandidatesResult
    ) -> bool:
        """Start a continuation lane for each stopped candidate, up to the room left; True when the pool is full."""
        started = 0
        for candidate in verdicts.stopped:
            if started >= verdicts.stopped_capacity_left:
                return False
            if ctx.started >= ctx.free_slots:
                return True
            if self._start_stopped(ctx, candidate):
                started += 1
        return False

    def _start_stopped(self, ctx: _Pass, candidate: ModelFloorFillStopped) -> bool:
        """One continuation start; True when a lane started."""
        unread = ctx.report_unread.get(candidate.lane)
        if unread is not None:
            self._refuse(ctx, candidate.key, f"report-unreadable:{unread}")
            return False
        before = ctx.started
        self._start_candidate(
            ctx, candidate.key, "STARTABLE", candidate.ticket, brief=candidate.brief
        )
        return ctx.started > before

    def _send_one_stopped(
        self, ctx: _Pass, verdicts: ModelFloorFillCandidatesResult, key: str
    ) -> None:
        for candidate in verdicts.stopped:
            if candidate.key == key:
                if ctx.started >= ctx.free_slots:
                    self._refuse(ctx, key, "no-free-slots")
                else:
                    self._start_stopped(ctx, candidate)
                return
        lane = key.removeprefix(STOPPED_COMPUTE_PREFIX)
        cause = next(
            (n.cause for n in verdicts.stopped_not_ready if n.lane == lane),
            "stopped-at-capacity"
            if verdicts.stopped_verdict == "AT-CAPACITY"
            else "unknown-stopped",
        )
        self._refuse(ctx, key, cause)

    def _send_one(
        self, ctx: _Pass, verdicts: ModelFloorFillCandidatesResult, key: str
    ) -> None:
        if key.startswith(STOPPED_COMPUTE_PREFIX):
            self._send_one_stopped(ctx, verdicts, key)
            return
        match = None
        for line in verdicts.lines:
            for candidate in line.candidates:
                if candidate.key == key:
                    match = candidate
        if match is None:
            self._refuse(ctx, key, self._why_refused(ctx, verdicts, key))
            return
        if ctx.started >= ctx.free_slots:
            self._refuse(ctx, key, "no-free-slots")
            return
        self._start_candidate(ctx, key, match.verdict, match.ticket)

    def _why_refused(
        self, ctx: _Pass, verdicts: ModelFloorFillCandidatesResult, key: str
    ) -> str:
        entry = ctx.state.entries.get(key)
        if entry is not None and entry.state is not EnumFloorFillEntryState.NONE:
            return f"held:{entry.state.value}"
        try:
            line_id, task_id = line_and_task(key)
        except ValueError:
            return "not-a-floor-key"
        for line in verdicts.lines:
            if line.line_id == line_id:
                for item in line.untickettable:
                    if item.key == key:
                        return item.cause
                for task in line.not_ready:
                    if task.task_id == task_id:
                        return f"not-ready:{task.cause}"
                return f"line:{line.verdict}"
        return "unknown-line"

    def _refuse(self, ctx: _Pass, key: str, cause: str) -> None:
        ctx.results.append(
            ModelFloorFillKeyResult(key=key, kind="refused", cause=cause)
        )

    def _start_candidate(
        self,
        ctx: _Pass,
        key: str,
        verdict: str,
        ticket: str,
        *,
        brief: str | None = None,
    ) -> str:
        """Mint if needed, reserve (a write), then start. Returns ``ok``, ``line-full``, ``no-slot``.

        A ``brief`` makes the start a continuation of a stopped lane: ``key`` is the compute's ``stopped:<lane>``, the
        entry is held under ``floor:stopped:<lane>``, the brief is saved before the start and its path is handed to the
        start node's ``--brief`` through ``floor_fill.stopped_runner_command``.
        """
        ctx.check_cancelled()
        if brief is not None:
            key = _state_key_of_stopped(key)
            try:
                line_and_task(key)
            except ValueError:
                self._refuse(ctx, key, "not-a-floor-key")
                return "ok"
            stored = self._reduce(
                ctx.state, ModelFloorFillTicketStored(key=key, ticket=ticket)
            )
            if stored.dropped_reason is not None:
                return "ok"
            self._write(ctx, stored.state)
        elif verdict == "NEEDS-TICKET":
            minted = self._tickets.mint(key)
            if minted.state != "ticket" or not minted.ticket:
                ctx.results.append(
                    ModelFloorFillKeyResult(
                        key=key,
                        kind="mint-refused",
                        cause=minted.cause or "mint-unavailable",
                    )
                )
                return "ok"
            ticket = minted.ticket
            stored = self._reduce(
                ctx.state, ModelFloorFillTicketStored(key=key, ticket=ticket)
            )
            if stored.dropped_reason is not None:
                return "ok"
            self._write(ctx, stored.state)
        reserve = ModelFloorFillReserveRequested(
            key=key,
            max_fill_lanes_per_line=(
                self._config.max_fill_lanes_per_line
                if brief is None
                else self._config.stopped_max_lanes
            ),
            slot_budget=ctx.free_slots - ctx.started - ctx.outstanding,
            landing_only=False,
            stop_signal=False,
            sent_window_minutes=self._config.sent_window_minutes,
            now=self._clock.now(),
        )
        reserved = self._reduce(ctx.state, reserve)
        if reserved.dropped_reason is not None:
            reason = reserved.dropped_reason
            if reason is EnumFloorFillDropReason.CAPACITY:
                return "line-full"
            if reason is EnumFloorFillDropReason.NO_SLOT:
                return "no-slot"
            return "ok"
        # The reserve write comes before the intent it authorises.
        self._write(ctx, reserved.state)
        (intent,) = reserved.intents
        ctx.check_cancelled()
        values = {
            "lane": intent.lane,
            "key": intent.key,
            "ticket": intent.ticket,
            "attempt": str(intent.attempt),
        }
        command = self._config.runner_command
        continuation = brief is not None
        if not continuation and any(BRIEF_PLACEHOLDER in part for part in command):
            # A floor-line start hands the start node a brief file too: the entry requires --brief, and a
            # line has no predecessor to continue, so the brief is the configured text for this line and task.
            try:
                brief = self._line_brief(intent.key, values)
            except ValueError:
                self._clear_failed_start(ctx, key, intent.attempt, intent.lane)
                ctx.results.append(
                    ModelFloorFillKeyResult(
                        key=key,
                        kind="failed",
                        lane=intent.lane,
                        ticket=intent.ticket,
                        cause="brief-unwritable:not-a-floor-key",
                    )
                )
                return "start-failed"
        if brief is not None:
            try:
                values["brief"] = self._briefs.save_brief(intent.lane, brief)
            except Exception as error:
                self._clear_failed_start(ctx, key, intent.attempt, intent.lane)
                ctx.results.append(
                    ModelFloorFillKeyResult(
                        key=key,
                        kind="failed",
                        lane=intent.lane,
                        ticket=intent.ticket,
                        cause=f"brief-unwritable:{_cause(error)}",
                    )
                )
                return "start-failed"
            if continuation:
                command = self._config.stopped_runner_command
        outcome = self._runner.start_detached(
            ModelLaneStartSpec(
                argv=_fill(command, values),
                environment=(
                    *sorted(self._config.process_environment.items()),
                    (ENV_KEY, intent.key),
                    (ENV_TICKET, intent.ticket),
                    (ENV_ATTEMPT, str(intent.attempt)),
                ),
                working_directory=self._config.process_working_directory,
                lane=intent.lane,
            )
        )
        if outcome.state == "started":
            ctx.started += 1
            ctx.results.append(
                ModelFloorFillKeyResult(
                    key=key, kind="started", lane=intent.lane, ticket=intent.ticket
                )
            )
            return "ok"
        self._clear_failed_start(ctx, key, intent.attempt, intent.lane)
        ctx.results.append(
            ModelFloorFillKeyResult(
                key=key,
                kind="failed",
                lane=intent.lane,
                ticket=intent.ticket,
                cause=outcome.cause or "start-failed",
            )
        )
        return "start-failed"

    def _line_brief(self, key: str, values: Mapping[str, str]) -> str:
        """The brief text of a floor-line start: ``line_brief_text`` filled with the line, the task and the start's names."""
        line_id, task_id = line_and_task(key)
        return _fill(
            (self._config.line_brief_text,),
            {
                **values,
                "line_id": line_id,
                "task_id": task_id,
                "plans_root": self._config.plans_root,
            },
        )[0]

    # ------------------------------------------------------------------ reads and writes

    def _clear_failed_start(
        self, ctx: _Pass, key: str, attempt: int, lane: str
    ) -> None:
        """A start that did not happen clears its reservation at once; the next tick offers the key again."""
        failed = self._reduce(
            ctx.state, ModelFloorFillStartFailed(key=key, attempt=attempt, lane=lane)
        )
        if failed.dropped_reason is None:
            self._write(ctx, failed.state)

    def _reduce(
        self, state: ModelFloorFillState, observation: ModelFloorFillObservation
    ) -> ModelFloorFillReduceOutput:
        return self._reducer.handle(
            ModelFloorFillReduceInput(state=state, observation=observation)
        )

    def _write(self, ctx: _Pass, next_state: ModelFloorFillState) -> None:
        """One conditional write of the row. A lost race ends the command; nothing is retried."""
        ctx.check_cancelled()
        landed = self._store.compare_and_set(
            self._config.scope,
            ctx.state.seq,
            next_state.seq,
            next_state.model_dump_json(),
        )
        if not landed:
            raise StaleStateError
        ctx.state = next_state
        ctx.writes += 1

    # ------------------------------------------------------------------ S6 and the answers

    def _finish(
        self,
        command: EnumFloorFillCommand,
        ctx: _Pass,
        *,
        hold: str,
        floor: ModelFloorFillCandidatesResult | None,
    ) -> ModelFloorFillAnswer:
        request = self._lines_request(ctx, hold, floor)
        rendered = self._lines.handle(request).rendered()
        lines = list(rendered)
        status = EnumFloorFillStatus.DEGRADED if ctx.unread else EnumFloorFillStatus.OK
        lines.extend(self._continuation_lines(ctx))
        for result in ctx.results:
            if command is EnumFloorFillCommand.SEND_KEY:
                if result.kind == "started":
                    lines.append(f"FLOOR-SENT key={result.key} lane={result.lane}")
                else:
                    lines.append(f"FLOOR-REFUSED key={result.key} cause={result.cause}")
                    status = EnumFloorFillStatus.FAILED
        if command is EnumFloorFillCommand.SEND_KEY and not ctx.results:
            lines.append("FLOOR-REFUSED key=none cause=nothing-to-send")
            status = EnumFloorFillStatus.FAILED
        answer = ModelFloorFillAnswer(
            command=command,
            status=status,
            lines=tuple(lines),
            key_results=tuple(ctx.results),
            exit_code=EXIT_CODE_BY_STATUS[status],
            state_seq=ctx.state.seq,
            observed_at=ctx.now,
            free_slots=self._free_slots_read(ctx),
            unowned_work=_unowned_work(floor),
            unread=tuple(ctx.unread),
        )
        if command is EnumFloorFillCommand.TICK:
            return self._publish(ctx, answer)
        return answer

    @staticmethod
    def _free_slots_read(ctx: _Pass) -> int | None:
        """The free slots the pool read saw, None when that read failed."""
        return (
            None if any(u.startswith("pool:") for u in ctx.unread) else ctx.free_slots
        )

    @staticmethod
    def _continuation_lines(ctx: _Pass) -> list[str]:
        """One line per continuation of a stopped lane this pass started, failed to start or could not brief."""
        out: list[str] = []
        for result in ctx.results:
            if result.key.startswith(STOPPED_STATE_PREFIX):
                stopped = result.key.removeprefix(STOPPED_STATE_PREFIX)
            elif result.key.startswith(STOPPED_COMPUTE_PREFIX):
                stopped = result.key.removeprefix(STOPPED_COMPUTE_PREFIX)
            else:
                continue
            if result.kind == "started":
                out.append(
                    f"NOTE stopped-continued:{stopped} | lane={result.lane} ticket={result.ticket}"
                )
            elif result.kind == "failed" or (result.cause or "").startswith(
                "report-unreadable"
            ):
                out.append(f"MISSING stopped-continue:{stopped} | cause={result.cause}")
        return out

    def _publish(
        self, ctx: _Pass, answer: ModelFloorFillAnswer
    ) -> ModelFloorFillAnswer:
        """Store the tick's answer: conditional, and never from a lower state sequence than the stored one."""
        key = self._config.scope + ANSWER_ROW_SUFFIX
        try:
            read = self._store.load(key)
            if read.payload is not None:
                try:
                    stored = ModelFloorFillStoredAnswer.model_validate_json(
                        read.payload
                    )
                except (ValidationError, ValueError):
                    return self._failed(
                        answer.command, "UNKNOWN fill-state:answer-unparseable", answer
                    )
                # A tick that observed less is never published over one that observed more: a lower state sequence is
                # older, and on an equal sequence (no state write between the two) the earlier observation is older.
                if ctx.state.seq < stored.state_seq or (
                    ctx.state.seq == stored.state_seq and ctx.now < stored.observed_at
                ):
                    return self._failed(answer.command, LINE_STALE_STATE, answer)
            payload = ModelFloorFillStoredAnswer(
                lines=answer.lines,
                status=answer.status,
                observed_at=ctx.now,
                seq=read.version + 1,
                state_seq=ctx.state.seq,
                free_slots=ctx.free_slots if ctx.free_slots_read else None,
                lanes_started=sum(1 for r in ctx.results if r.kind == "started"),
            ).model_dump_json()
            if not self._store.compare_and_set(
                key, read.version, read.version + 1, payload
            ):
                return self._failed(answer.command, LINE_STALE_STATE, answer)
        except FloorFillUnreadableError as error:
            return self._failed(
                answer.command, f"UNKNOWN fill-state:{error.cause}", answer
            )
        return answer

    def _lines_request(
        self,
        ctx: _Pass,
        hold: str,
        floor: ModelFloorFillCandidatesResult | None,
    ) -> ModelFloorFillLinesRequest:
        lines: list[ModelFloorFillLinesLine] = []
        if floor is not None and floor.verdict == "READ":
            lines = [_lines_line(line) for line in floor.lines]
        entries = tuple(
            ModelFloorFillLinesEntry(
                key=e.key,
                line_id=_line_of(e.key),
                state=EnumFloorFillLinesEntryState(e.state.value),
                lane=e.lane,
                ended=e.ended,
                reserved_at=e.reserved_at,
            )
            for e in ctx.state.entries.values()
        )
        unresolved = tuple(
            e.key
            for e in ctx.state.entries.values()
            if ctx.ledger_unread and e.state is EnumFloorFillEntryState.RESERVED
        )
        start_results = tuple(
            ModelFloorFillLinesStartResult(
                key=r.key,
                kind=EnumFloorFillLinesStartKind(r.kind),
                lane=r.lane if r.kind == "started" else None,
                cause=r.cause if r.kind != "started" else None,
            )
            for r in ctx.results
            if r.kind in ("started", "failed", "mint-refused")
        )
        return ModelFloorFillLinesRequest(
            unread=tuple(ctx.unread),
            lines=tuple(lines),
            entries=entries,
            now=ctx.now,
            reserved_timeout_seconds=self._config.reserved_timeout_seconds,
            unresolved_keys=unresolved,
            start_results=start_results,
            free_slots_after=max(0, ctx.free_slots - ctx.started - ctx.outstanding),
            hold=hold,
        )

    def _stale(self, command: EnumFloorFillCommand, ctx: _Pass) -> ModelFloorFillAnswer:
        return self._failed(
            command,
            LINE_STALE_STATE,
            ModelFloorFillAnswer(
                command=command,
                status=EnumFloorFillStatus.FAILED,
                key_results=tuple(ctx.results),
                exit_code=EXIT_CODE_BY_STATUS[EnumFloorFillStatus.FAILED],
                state_seq=ctx.state.seq,
                observed_at=ctx.now,
            ),
        )

    def _failed(
        self,
        command: EnumFloorFillCommand,
        line: str,
        base: ModelFloorFillAnswer | None = None,
    ) -> ModelFloorFillAnswer:
        """A pass that did not complete: the one line, ``FAILED``, and the starts earlier writes had committed."""
        results = base.key_results if base is not None else ()
        return ModelFloorFillAnswer(
            command=command,
            status=EnumFloorFillStatus.FAILED,
            lines=(line,),
            key_results=results,
            exit_code=EXIT_CODE_BY_STATUS[EnumFloorFillStatus.FAILED],
            state_seq=base.state_seq if base is not None else 0,
            observed_at=base.observed_at if base is not None else None,
        )

    # ------------------------------------------------------------------ read-only commands

    def _lines_command(self) -> ModelFloorFillAnswer:
        """Print the stored answer of the last tick, judged by its own ``observed_at``."""
        read = self._store.load(self._config.scope + ANSWER_ROW_SUFFIX)
        now = self._clock.now()
        if read.payload is None:
            return self._degraded(
                EnumFloorFillCommand.LINES, "UNKNOWN floor-fill-answer-absent", now
            )
        try:
            stored = ModelFloorFillStoredAnswer.model_validate_json(read.payload)
        except (ValidationError, ValueError):
            raise FloorFillUnreadableError("answer-unparseable") from None
        age = now - stored.observed_at
        if age > timedelta(minutes=self._config.max_age_minutes):
            minutes = int(age.total_seconds() // 60)
            return self._degraded(
                EnumFloorFillCommand.LINES,
                f"UNKNOWN floor-fill-answer-stale:{minutes}m",
                now,
            )
        return ModelFloorFillAnswer(
            command=EnumFloorFillCommand.LINES,
            status=stored.status,
            lines=stored.lines,
            exit_code=EXIT_CODE_BY_STATUS[stored.status],
            state_seq=stored.state_seq,
            observed_at=stored.observed_at,
        )

    @staticmethod
    def _degraded(
        command: EnumFloorFillCommand, line: str, now: datetime
    ) -> ModelFloorFillAnswer:
        return ModelFloorFillAnswer(
            command=command,
            status=EnumFloorFillStatus.DEGRADED,
            lines=(line,),
            exit_code=EXIT_CODE_BY_STATUS[EnumFloorFillStatus.DEGRADED],
            observed_at=now,
        )

    def _inspect(self) -> ModelFloorFillAnswer:
        """Read-only: T1's verdict for every line, the row's ``seq`` and the observation time."""
        state = self._read_state()
        ctx = _Pass(state, self._clock.now())
        floor_text = self._read_facts(ctx)
        if floor_text is None:
            return self._degraded(
                EnumFloorFillCommand.INSPECT,
                f"UNKNOWN floor-unread:{_unread_cause(ctx.unread, 'floor')}",
                ctx.now,
            )
        plan_texts = self._plan_texts(ctx, floor_text)
        payloads = tuple(self._tickets.payload_verdicts(floor_text, plan_texts))
        verdicts = self._verdicts(ctx, floor_text, payloads)
        if verdicts.verdict == "FLOOR-UNREAD":
            return self._degraded(
                EnumFloorFillCommand.INSPECT,
                f"UNKNOWN floor-unread:{verdicts.unread_cause}",
                ctx.now,
            )
        out = [
            "INSPECT "
            + json.dumps(
                {
                    "line": line.line_id,
                    "verdict": line.verdict,
                    "next": line.candidates[0].task_id if line.candidates else None,
                    "capacity_left": line.capacity_left,
                },
                sort_keys=True,
            )
            for line in verdicts.lines
        ]
        out.append(f"INSPECT seq={state.seq} observed_at={ctx.now.isoformat()}")
        return ModelFloorFillAnswer(
            command=EnumFloorFillCommand.INSPECT,
            status=EnumFloorFillStatus.OK,
            lines=tuple(out),
            exit_code=EXIT_CODE_BY_STATUS[EnumFloorFillStatus.OK],
            state_seq=state.seq,
            observed_at=ctx.now,
            free_slots=self._free_slots_read(ctx),
            unowned_work=_unowned_work(verdicts),
            unread=tuple(ctx.unread),
        )


def _unowned_work(floor: ModelFloorFillCandidatesResult | None) -> int | None:
    """How many floor lines had a task left to start (startable, or startable once ticketed); None when not read."""
    if floor is None or floor.verdict != "READ":
        return None
    return sum(
        1 for line in floor.lines if line.verdict in ("STARTABLE", "NEEDS-TICKET")
    )


def _cause(error: BaseException) -> str:
    if isinstance(error, FloorFillUnreadableError):
        return error.cause
    return type(error).__name__


def _unread_cause(unread: list[str], source: str) -> str:
    for item in unread:
        head, _, cause = item.partition(":")
        if head == source:
            return cause
    return "unknown"


def _lines_line(line: ModelFloorFillLine) -> ModelFloorFillLinesLine:
    verdict = EnumFloorFillLinesVerdict(line.verdict)
    if verdict in (
        EnumFloorFillLinesVerdict.STARTABLE,
        EnumFloorFillLinesVerdict.NEEDS_TICKET,
    ):
        first = line.candidates[0]
        return ModelFloorFillLinesLine(
            line_id=line.line_id,
            verdict=verdict,
            next_task_id=first.task_id,
            ticket=first.ticket or None,
        )
    if verdict is EnumFloorFillLinesVerdict.UNTICKETABLE:
        return ModelFloorFillLinesLine(
            line_id=line.line_id,
            verdict=verdict,
            untickable=tuple(
                ModelFloorFillLinesUntickable(task_id=u.task_id, cause=u.cause)
                for u in line.untickettable
            ),
        )
    if verdict is EnumFloorFillLinesVerdict.NO_STARTABLE:
        cause = (
            "; ".join(f"{n.task_id}={n.cause}" for n in line.not_ready) or "no-tasks"
        )
        return ModelFloorFillLinesLine(
            line_id=line.line_id, verdict=verdict, cause=cause
        )
    return ModelFloorFillLinesLine(line_id=line.line_id, verdict=verdict)


__all__: list[str] = [
    "ANSWER_ROW_SUFFIX",
    "FLOOR_TASK_CLASS",
    "FloorFillOrchestrator",
    "StaleStateError",
]
