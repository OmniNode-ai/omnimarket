# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reading writer: the only writer of reading rows (plan section 12, Gates).

It reads ledger rows through the configured source, hands them to node_reading_compute, checks
the row key against the readings already on the ledger, and appends the reading row. It writes
reading rows only and never a gate, a stop or an admission: a reading informs, it refuses nothing.

* A window is runnable only after its cutoff (window end plus the close delay).
* The same row key with the same content is already written and is not written again.
* The same row key with different content is a replay failure: the earlier row stands, and a
  ``replay-failed`` row (NOT_WORKING) records the attempt.
* A conflicting duplicate in the evidence fails the window (outcome ``window-failed``).
* A source that cannot be read gives an UNKNOWN row (outcome ``source-unreadable``).
* A probe (``write=False``) computes everything and appends nothing.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from pydantic import ValidationError

from omnimarket.models.model_reading import (
    EnumReadingOutcome,
    EnumReadingVerdict,
    ModelLedgerEvidenceRow,
    ModelPieceReadingSpec,
    ModelReadingComputeRequest,
    ModelReadingComputeResult,
    ModelReadingPieceOutcome,
    ModelReadingSourceRows,
    ModelReadingWindowCommand,
    ModelReadingWindowResult,
)
from omnimarket.nodes.node_reading_compute.handlers.handler_reading_compute import (
    HandlerReadingCompute,
    reason_token,
    stamp_text,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelReadingOverlay
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLandingRead,
    ModelLedgerQuery,
    ModelLedgerRead,
    ProtocolLandingSource,
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)
from omnimarket.protocols.protocol_effect_backend_report_source import (
    ProtocolEffectBackendReportSource,
)

COMPUTE_CONTRACT = (
    Path(__file__).resolve().parents[2] / "node_reading_compute" / "contract.yaml"
)
WRITER_CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"
_ROW_TYPE = "STATUS"
_ROW_SOURCE_CELL = "src=reading"
_UNREAD = "unread"
#: The error a source read answers with once the cycle's failed-read budget is spent and a later read has failed too.
_BUDGET_SPENT = "read-budget-spent"
#: The ledger token of a piece whose source stayed unreadable through its inline retries and is held for the end-of-run
#: final pass, which reads the source again; no row is written for the piece until that pass.
_DEFERRED = "deferred-final-read"
#: The ledger token of a piece whose replay check could not read the ledger; the read error follows it.
_REPLAY_CHECK_FAILED = "append-failed:replay-check-"
#: How far back the reading rows are read that the owner escalation counts.
_ESCALATION_WINDOW_HOURS = 24
#: How far back a MSG with the same piece-and-reason key is looked for before another is appended.
_ESCALATION_LOOKBACK_DAYS = 30
#: The row type and source cell of every reading row; other handlers of this node import them.
ROW_TYPE = _ROW_TYPE
ROW_SOURCE_CELL = _ROW_SOURCE_CELL


def _identity_with(content_hash: str, token: str) -> str:
    """The content hash widened with the two-backend token, at the length of the hash it replaces."""
    digest = hashlib.sha256(f"{content_hash}|{token}".encode()).hexdigest()
    return digest[: len(content_hash)]


def load_revision(path: Path = COMPUTE_CONTRACT) -> str:
    """The reading's revision: the compute node's declared version, never a literal here."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    version = contract["node_version"]
    return f"{version['major']}.{version['minor']}.{version['patch']}"


def load_friction(path: Path = WRITER_CONTRACT) -> dict[str, str]:
    """The ticket and cost the all-pieces-unreadable FRICTION row cites, from the writer's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {key: str(value) for key, value in contract["friction"].items()}


def _shared_read_error(outcomes: tuple[ModelReadingPieceOutcome, ...]) -> str | None:
    """The one read error every piece of a window failed on, or None.

    A piece fails on a read when its source is unreadable (reason ``source-unreadable:<source>:<error>``) or its
    replay check could not read the ledger (ledger ``append-failed:replay-check-<error>``). A piece with no producer
    reads no source and is left out; any other piece makes the answer None, as do two different errors.
    """
    errors: set[str] = set()
    for piece in outcomes:
        if piece.ledger.startswith(_REPLAY_CHECK_FAILED):
            errors.add(piece.ledger.removeprefix(_REPLAY_CHECK_FAILED))
        elif piece.outcome is EnumReadingOutcome.SOURCE_UNREADABLE:
            errors.update(
                reason.split(":", 2)[2]
                for reason in piece.reasons
                if reason.startswith("source-unreadable:") and reason.count(":") >= 2
            )
        elif not any(reason.startswith("no-producer") for reason in piece.reasons):
            return None
    return errors.pop() if len(errors) == 1 else None


def load_escalation(path: Path = WRITER_CONTRACT) -> dict[str, str]:
    """Who a reading stuck red is handed to, the ticket the MSG cites and the hourly runs it must stay red for."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {key: str(value) for key, value in contract["owner_escalation"].items()}


def load_topics(path: Path = WRITER_CONTRACT) -> dict[str, str]:
    """Topics by role from the writer's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def window_for(
    now: datetime, length_seconds: int, close_delay_seconds: int
) -> tuple[datetime, datetime, datetime]:
    """The latest closed window as (start, end, cutoff); ends are multiples of the length."""
    seconds = int((now - timedelta(seconds=close_delay_seconds)).timestamp())
    end = datetime.fromtimestamp(seconds - seconds % length_seconds, UTC)
    return (
        end - timedelta(seconds=length_seconds),
        end,
        end + timedelta(seconds=close_delay_seconds),
    )


def _clean(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def build_reading_row(
    result: ModelReadingComputeResult,
    *,
    lane: str,
    actor: str,
    published_at: datetime,
    probed_at: datetime,
    max_age_seconds: int,
    attempt: str | None = None,
    two_backend_pending: str | None = None,
) -> str:
    """The reading row the floor draws: one STATUS row, every cell one token."""
    cells = [
        f"lane={lane}",
        _ROW_SOURCE_CELL,
        f"actor={actor}",
        "model=none",
        f"piece={result.piece}",
        f"name={reason_token(result.name)}",
        f"verdict={result.verdict.value}",
        f"outcome={result.outcome.value}",
        f"reason={','.join(result.reasons)}",
    ]
    if result.basis:
        cells.append(f"basis={reason_token(result.basis)}")
    cells += [
        f"window_start={stamp_text(result.window_start)}",
        f"window_end={stamp_text(result.window_end)}",
        f"probed_at={stamp_text(probed_at)}",
        f"published_at={stamp_text(published_at)}",
        f"max_age={max_age_seconds}",
        f"key={result.row_key}",
        f"content={attempt or result.content_hash}",
        f"order_hash={result.order_hash[:12]}",
        f"overlay_hash={result.overlay_hash[:12]}",
        f"revision={result.revision}",
        f"manifest={result.manifest_hash[:12]}",
        f"rows_read={result.rows_read}",
    ]
    if two_backend_pending is not None:
        cells.append(f"two_backend_pending={two_backend_pending}")
    cells += [
        _clean(f"injected fault: {result.injected_fault}"),
    ]
    return f"{stamp_text(published_at)} | {_ROW_TYPE} | " + " | ".join(cells)


class HandlerReadingWriter:
    """Run the readings of one closed window and append their rows."""

    def __init__(
        self,
        *,
        overlay: ModelReadingOverlay,
        source: ProtocolLedgerRowSource,
        appender: ProtocolReadingAppender,
        clock: Callable[[], datetime],
        compute: HandlerReadingCompute | None = None,
        revision: str | None = None,
        landing: ProtocolLandingSource | None = None,
        two_backend_source: ProtocolEffectBackendReportSource | None = None,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self._pause = pause
        self._landing = landing
        self._two_backend_source = two_backend_source
        self._overlay = overlay
        self._source = source
        self._appender = appender
        self._clock = clock
        self._compute = compute or HandlerReadingCompute()
        self._revision = revision or load_revision()
        # Answers read earlier in the cycle being run, by query: see _read. Emptied when a window starts.
        self._cycle_reads: dict[ModelLedgerQuery, ModelLedgerRead] = {}
        # Seconds this handle() call has spent on source reads that failed; the overlay's read_retry budget bounds it.
        self._failed_read_seconds: float = 0.0
        # Set when a read that failed after that budget was spent: every later read of the cycle reads _BUDGET_SPENT.
        self._reads_stopped: bool = False
        # Set while the end-of-run final pass reads deferred sources again: there, a read is tried once and never paused.
        self._final_pass_active: bool = False

    # -- the window -------------------------------------------------------------------------

    def handle(self, command: ModelReadingWindowCommand) -> ModelReadingWindowResult:
        self._cycle_reads = {}
        self._failed_read_seconds = 0.0
        self._reads_stopped = False
        self._final_pass_active = False
        now = self._clock().astimezone(UTC)
        length = self._overlay.window.length_seconds
        delay = self._overlay.window.close_delay_seconds
        start = command.window_start.astimezone(UTC)
        if int(start.timestamp()) % length != 0:
            return self._failed(command, "window-not-aligned")
        end = start + timedelta(seconds=length)
        cutoff = end + timedelta(seconds=delay)
        if now < cutoff:
            return self._failed(command, "window-open", start, end, cutoff)
        declared = {spec.piece for spec in self._overlay.pieces}
        unknown = sorted(set(command.pieces) - declared)
        if unknown:
            return self._failed(
                command, f"unknown-pieces:{unknown}", start, end, cutoff
            )
        escalation = self._escalate_unowned(start, now) if command.write else ""
        wanted = command.pieces or tuple(self._overlay.order)
        retry = self._overlay.read_retry
        reread = retry.reread_budget_seconds if retry is not None else None
        defer = command.write and reread is not None
        outcomes = tuple(
            self._piece(
                self._overlay.spec(piece),
                start,
                end,
                cutoff,
                now,
                command.write,
                defer_unreadable=defer,
            )
            for piece in wanted
        )
        if command.write:
            deferred = [i for i, o in enumerate(outcomes) if o.ledger == _DEFERRED]
            if deferred and reread is not None:
                outcomes = self._final_pass(
                    outcomes, deferred, start, end, cutoff, now, reread
                )
            outcomes = self._retry_failed(outcomes, start, end, cutoff, now)
            self._record_friction(outcomes, start, now)
        return ModelReadingWindowResult(
            correlation_id=command.correlation_id,
            status="completed",
            window_start=start,
            window_end=end,
            cutoff=cutoff,
            pieces=outcomes,
            escalation=escalation,
        )

    def _record_friction(
        self,
        outcomes: tuple[ModelReadingPieceOutcome, ...],
        start: datetime,
        now: datetime,
    ) -> None:
        """One FRICTION row for a window whose every failing piece failed on the same read error (OMN-26578).

        Eighteen UNKNOWN readings an hour on one cause (a read command that exits 2) used to leave no row that names the
        cause once. The row's request id is fixed by the window and the error, so a rerun of the window appends it once.
        A failed append of this row changes no outcome: the readings above are the node's output.
        """
        error = _shared_read_error(outcomes)
        if error is None:
            return
        friction = load_friction()
        cause = reason_token(error)
        row = (
            f"{stamp_text(now)} | FRICTION | lane={self._overlay.publish.lane} | "
            f"existing={friction['existing']} | cost={friction['cost']} | class=read-failure | "
            f"window_start={stamp_text(start)} | pieces={len(outcomes)} | error={cause} | "
            f"every piece of the window failed on the one read error {cause}"
        )
        request_id = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"friction|{stamp_text(start)}|{cause}")
        )
        self._appender.append(row + "\n", request_id)

    def _escalate_unowned(self, start: datetime, now: datetime) -> str:
        """One MSG to the orchestrator for each piece whose last N reading rows on the ledger are red on one reason.

        A reading that stays NOT_WORKING or UNKNOWN used to end as a ledger row nobody owned. This reads only rows
        already on the ledger, before any piece of the run is read, so a run the unit kills at its time limit still
        escalates: the last N non-drill reading rows of a piece within a day of this run (one per window, any
        windows, not only consecutive ones) count when they share one red reason. A piece with no producer yet
        (``no-producer:``) is left alone. The MSG is keyed by piece and reason: a key already on the ledger appends
        nothing, and the request id is fixed by the key as a second guard. The MSG carries the ``id=`` cell the
        ledger judge requires. Returns ``""``, or ``refused:<text>`` for the first append the ledger did not take, so
        the run can print it; a read that fails changes no outcome: the readings are the node's output.
        """
        settings = load_escalation()
        runs = int(settings["consecutive_runs"])
        red = {EnumReadingVerdict.NOT_WORKING.value, EnumReadingVerdict.UNKNOWN.value}
        publish = self._overlay.publish
        history = self._read(
            ModelLedgerQuery(
                since=now - timedelta(hours=_ESCALATION_WINDOW_HOURS),
                until=now + timedelta(seconds=1),
                row_type=_ROW_TYPE,
                lane=publish.lane,
                term=publish.reading_term,
            )
        )
        if history.error is not None:
            return ""
        by_piece: dict[str, dict[str, tuple[datetime, dict[str, str]]]] = {}
        for row in history.rows:
            piece = row.cells.get("piece")
            window = row.cells.get("window_start")
            if piece is None or window is None or row.cells.get("drill") == "yes":
                continue
            kept = by_piece.setdefault(piece, {}).get(window)
            if kept is None or row.stamp > kept[0]:
                by_piece[piece][window] = (row.stamp, row.cells)
        refused = ""
        for piece in sorted(by_piece, key=lambda text: (len(text), text)):
            last = sorted(by_piece[piece].values(), key=lambda item: item[0])[-runs:]
            reasons = {cells.get("reason", "") for _, cells in last}
            if (
                len(last) < runs
                or len(reasons) != 1
                or any(cells.get("verdict") not in red for _, cells in last)
            ):
                continue
            reason = reasons.pop()
            if not reason or any(
                part.startswith("no-producer:") for part in reason.split(",")
            ):
                continue
            key = f"piece-{piece}-{reason_token(reason)}"
            known = self._source.read(
                ModelLedgerQuery(
                    since=now - timedelta(days=_ESCALATION_LOOKBACK_DAYS),
                    until=now + timedelta(seconds=1),
                    row_type="MSG",
                    term=f"key={key}",
                )
            )
            if known.error is not None or known.rows:
                continue
            number = int(piece) if piece.isdigit() else None
            name = (
                self._overlay.spec(number).name
                if number in {spec.piece for spec in self._overlay.pieces}
                else f"piece {piece}"
            )
            verdict = last[-1][1].get("verdict", "")
            msg = (
                f"{stamp_text(now)} | MSG | from={publish.lane} | "
                f"id={stamp_text(now)}-{publish.lane} | to={settings['to']} | "
                f"ticket={settings['ticket']} | piece={piece} | key={key} | "
                + _clean(
                    f"piece {piece} ({name}) read {verdict} on the one reason {reason} "
                    f"in its last {runs} readings and has no owner: take it as owned work"
                )
            )
            request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"unowned-reading|{key}"))
            outcome = self._appender.append(msg + "\n", request_id)
            if not outcome.ok and not refused:
                refused = f"refused:{_clean(outcome.message or outcome.status)}"
        return refused

    def _retry_failed(
        self,
        outcomes: tuple[ModelReadingPieceOutcome, ...],
        start: datetime,
        end: datetime,
        cutoff: datetime,
        now: datetime,
    ) -> tuple[ModelReadingPieceOutcome, ...]:
        """Write again each piece whose append failed, for the passes the overlay declares (OMN-23119).

        An hourly tick that drops one piece leaves its reading older than the bound at the next tick, so a failed append is
        retried in the same run. The window, the clock and so the row key and content are the same, so a row that did land
        before its reply timed out reads back as already written, and a failing piece keeps its append-failed outcome.
        """
        retry = self._overlay.append_retry
        if retry is None:
            return outcomes
        current = list(outcomes)
        for _ in range(retry.passes):
            failed = [
                i for i, o in enumerate(current) if o.ledger.startswith("append-failed")
            ]
            if not failed:
                break
            self._pause(retry.pause_seconds)
            # A row a lost reply left behind must be read back, so a retry pass asks the ledger again.
            self._cycle_reads = {}
            for i in failed:
                current[i] = self._piece(
                    self._overlay.spec(current[i].piece), start, end, cutoff, now, True
                )
        return tuple(current)

    def _final_pass(
        self,
        outcomes: tuple[ModelReadingPieceOutcome, ...],
        deferred: list[int],
        start: datetime,
        end: datetime,
        cutoff: datetime,
        now: datetime,
        reread: int,
    ) -> tuple[ModelReadingPieceOutcome, ...]:
        """Read again each piece whose source stayed unreadable through its inline retries, at the end of the run.

        A source that stayed unreadable left its piece UNKNOWN, and an hourly tick that leaves one is an hour with
        that reading missing; before the run's rows are finished, each deferred piece is computed once more. Its
        read is tried once, with no pause and no further passes; the overlay's reread budget bounds the seconds the
        pass spends starting those reads, and the first read that fails once the budget is spent stops the pass's
        later reads at read-budget-spent. The pass never sleeps: its only wait is the budget itself.
        """
        current = list(outcomes)
        stopped_before = self._reads_stopped
        self._final_pass_active = True
        self._reads_stopped = False
        try:
            started = self._clock()
            for i in deferred:
                if (self._clock() - started).total_seconds() >= reread:
                    self._reads_stopped = True
                current[i] = self._piece(
                    self._overlay.spec(current[i].piece), start, end, cutoff, now, True
                )
        finally:
            # The pass's own stop is not the cycle's: the append retry after it reads as it would have without the pass.
            self._final_pass_active = False
            self._reads_stopped = stopped_before
        return tuple(current)

    @staticmethod
    def _failed(
        command: ModelReadingWindowCommand,
        why: str,
        start: datetime | None = None,
        end: datetime | None = None,
        cutoff: datetime | None = None,
    ) -> ModelReadingWindowResult:
        return ModelReadingWindowResult(
            correlation_id=command.correlation_id,
            status="failed",
            window_start=start,
            window_end=end,
            cutoff=cutoff,
            failure=why,
        )

    # -- one piece --------------------------------------------------------------------------

    def _two_backend_pending(self, piece: int) -> str | None:
        """The count of effects not yet on both backends for the piece that carries it; ``unread`` if the list is."""
        setting = self._overlay.two_backend
        if setting is None or setting.piece != piece:
            return None
        if self._two_backend_source is None:
            return _UNREAD
        read = self._two_backend_source.read()
        if read.report is None or read.report.incomplete_cause:
            return _UNREAD
        return str(read.report.not_on_both_count)

    def _read_again_on_error(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        """Read a source; when the read fails, ask again for the passes the overlay declares (OMN-23119).

        The bound of the read is never raised: a slow bus reply is asked for again, and a source that stays dead
        still reads UNKNOWN after the last pass. When the overlay sets read_retry budget_seconds (OMN-23519) the
        seconds one cycle spends on failed reads (the attempts and the pauses between them) are bounded: once
        spent, a read is tried once and not again, and the first such read that fails stops every later read of
        the cycle, which reads read-budget-spent at once, so a stalled bus cannot use up the unit's whole time
        and leave the later pieces without a row. A read that answers after the budget is spent keeps the cycle going.
        The end-of-run final pass comes through here too: each deferred source is read once, with no pause and no
        further passes, and the pass's first read that fails stops its later reads at read-budget-spent.
        """
        if self._final_pass_active:
            if self._reads_stopped:
                return ModelLedgerRead(error=_BUDGET_SPENT)
            read = self._source.read(query)
            if read.error is not None:
                self._reads_stopped = True
            return read
        retry = self._overlay.read_retry
        budget = retry.budget_seconds if retry is not None else None
        if budget is not None and self._reads_stopped:
            return ModelLedgerRead(error=_BUDGET_SPENT)
        spent_before = budget is not None and self._failed_read_seconds >= budget
        started = self._clock()
        read = self._source.read(query)
        if retry is not None:
            for _ in range(retry.passes):
                if read.error is None:
                    break
                elapsed = (self._clock() - started).total_seconds()
                if budget is not None and self._failed_read_seconds + elapsed >= budget:
                    break
                self._pause(retry.pause_seconds)
                read = self._source.read(query)
        if read.error is not None:
            self._failed_read_seconds += (self._clock() - started).total_seconds()
            if spent_before:
                self._reads_stopped = True
        return read

    def _read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        """One read per distinct query in a cycle (OMN-23119).

        The replay check asks the same question, the reading rows of this window, once for every
        computed piece. Through the command route each ask is a process and a bus round trip of
        its own, about 9 s when the lab is quiet and the 60 s bus timeout when the read node is
        stalled, and the one that stalls turns its piece UNKNOWN for the hour. An answer is kept
        only when it was read: an error is never kept, so the next ask reads again. A read that
        fails is asked again for the passes the overlay's read_retry declares.
        """
        kept = self._cycle_reads.get(query)
        if kept is not None:
            return kept
        read = self._read_again_on_error(query)
        if read.error is None:
            self._cycle_reads[query] = read
        return read

    def _evidence(
        self, spec: ModelPieceReadingSpec, end: datetime
    ) -> tuple[ModelReadingSourceRows, ...]:
        gathered = []
        for source in spec.all_sources:
            read = self._read(
                ModelLedgerQuery(
                    since=end - timedelta(seconds=source.max_age_seconds),
                    until=end,
                    row_type=source.row_type,
                    lane=source.lane,
                    term=source.term,
                )
            )
            gathered.append(
                ModelReadingSourceRows(
                    source_id=source.source_id, rows=read.rows, error=read.error
                )
            )
        return tuple(gathered)

    def _landing_read(
        self, spec: ModelPieceReadingSpec, now: datetime
    ) -> ModelLandingRead:
        if spec.landing is None:
            return ModelLandingRead()
        if self._landing is None:
            return ModelLandingRead(error="no landing source wired")
        return self._landing.read(spec.landing, now)

    def _existing(
        self, piece: int, window_start: datetime, window_end: datetime, now: datetime
    ) -> tuple[tuple[ModelLedgerEvidenceRow, ...], str | None]:
        publish = self._overlay.publish
        read = self._read(
            ModelLedgerQuery(
                since=window_end,
                until=now + timedelta(seconds=1),
                row_type=_ROW_TYPE,
                lane=publish.lane,
                term=publish.reading_term,
            )
        )
        if read.error is not None:
            return (), read.error
        mine = tuple(
            row
            for row in read.rows
            if row.cells.get("piece") == str(piece)
            and row.cells.get("window_start") == stamp_text(window_start)
            and row.cells.get("outcome")
            in (EnumReadingOutcome.READ.value, EnumReadingOutcome.WINDOW_FAILED.value)
        )
        return mine, None

    def _piece(
        self,
        spec: ModelPieceReadingSpec,
        start: datetime,
        end: datetime,
        cutoff: datetime,
        now: datetime,
        write: bool,
        defer_unreadable: bool = False,
    ) -> ModelReadingPieceOutcome:
        landing = self._landing_read(spec, now)
        result = self._compute.handle(
            ModelReadingComputeRequest(
                spec=spec,
                window_start=start,
                window_end=end,
                cutoff=cutoff,
                order_hash=self._overlay.order_hash(),
                overlay_hash=self._overlay.overlay_hash(spec.piece),
                revision=self._revision,
                sources=self._evidence(spec, end),
                landing=landing.snapshot,
                landing_error=landing.error,
            )
        )

        pending = self._two_backend_pending(spec.piece)
        token = (
            None
            if pending is None
            else "two-backend-unread"
            if pending == _UNREAD
            else f"two-backend-pending-{pending}"
        )

        base_content_hash = result.content_hash

        def tagged(final: ModelReadingComputeResult) -> ModelReadingComputeResult:
            """The result with the two-backend reason and an identity that covers it, so another count is another content."""
            if token is None:
                return final
            update: dict[str, object] = {
                "content_hash": _identity_with(base_content_hash, token)
            }
            if token not in final.reasons:
                update["reasons"] = (*final.reasons, token)
            return final.model_copy(update=update)

        result = tagged(result)

        def outcome(
            final: ModelReadingComputeResult, ledger: str, row: str | None = None
        ) -> ModelReadingPieceOutcome:
            return ModelReadingPieceOutcome(
                piece=final.piece,
                verdict=final.verdict,
                outcome=final.outcome,
                reasons=final.reasons,
                row_key=final.row_key,
                ledger=ledger,
                row=row,
            )

        # A source that stayed unreadable through its inline retries is not written UNKNOWN yet: the piece is held
        # for the end-of-run final pass, which reads the source again, and no row is written for it here.
        if (
            defer_unreadable
            and write
            and result.outcome is EnumReadingOutcome.SOURCE_UNREADABLE
        ):
            return outcome(result, _DEFERRED)

        if not write:
            return outcome(result, "not-written")
        attempt: str | None = None
        if result.outcome.is_computed:
            existing, error = self._existing(spec.piece, start, end, now)
            if error is not None:
                return outcome(
                    result, f"append-failed:replay-check-{reason_token(error)}"
                )
            same_key = [
                row for row in existing if row.cells.get("key") == result.row_key
            ]
            if same_key:
                if all(
                    row.cells.get("content") == result.content_hash for row in same_key
                ):
                    return outcome(result, "already-written")
                attempt = result.content_hash
                result = result.model_copy(
                    update={
                        "verdict": EnumReadingVerdict.NOT_WORKING,
                        "outcome": EnumReadingOutcome.REPLAY_FAILED,
                        "reasons": (
                            "replay-failed:key-reused-with-different-content",
                            f"attempt-content-{attempt[:12]}",
                        ),
                    }
                )
                result = tagged(result)
        elif result.outcome is EnumReadingOutcome.SOURCE_UNREADABLE:
            # A computed reading is immutable under its row key (OMN-23119): a later run whose source timed out must not
            # put an UNKNOWN row over the reading the window already has. With none, the attempt is still recorded.
            existing, error = self._existing(spec.piece, start, end, now)
            if error is None and any(
                row.cells.get("key") == result.row_key for row in existing
            ):
                return outcome(result, "kept-computed-reading")
        row = build_reading_row(
            result,
            two_backend_pending=pending,
            lane=self._overlay.publish.lane,
            actor=self._overlay.publish.actor,
            published_at=now,
            probed_at=now,
            max_age_seconds=self._overlay.publish.publish_max_age_seconds,
            attempt=attempt,
        )
        request_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                "|".join(
                    (
                        result.row_key,
                        attempt or result.content_hash,
                        result.outcome.value,
                        "" if result.outcome.is_computed else stamp_text(now),
                    )
                ),
            )
        )
        appended = self._appender.append(row + "\n", request_id)
        if not appended.ok:
            why = f":{reason_token(appended.message)}" if appended.message else ""
            return outcome(result, f"append-failed:{appended.status}{why}", row)
        return outcome(
            result,
            "written" if appended.status == "accepted" else "already-written",
            row,
        )


def events_of(
    result: ModelReadingWindowResult, topics: dict[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The events a run produces, in order, all under its correlation id.

    A piece reading is ``reading_piece_written``. A piece whose reading is a failure of the
    reading itself (window failed, replay failed, source unreadable, append failed) is
    ``reading_piece_failed``. The run ends in ``reading_window_completed``, or in
    ``reading_window_failed`` when no window could be run.
    """
    if result.status == "failed":
        return [
            (
                topics["reading_window_failed"],
                {"correlation_id": result.correlation_id, "failure": result.failure},
            )
        ]
    failed = {id(piece) for piece in result.failed_pieces}
    events: list[tuple[str, dict[str, object]]] = []
    for piece in result.pieces:
        topic = (
            topics["reading_piece_failed"]
            if id(piece) in failed or piece.outcome is not EnumReadingOutcome.READ
            else topics["reading_piece_written"]
        )
        events.append(
            (
                topic,
                {
                    "correlation_id": result.correlation_id,
                    "piece": piece.piece,
                    "verdict": piece.verdict.value,
                    "outcome": piece.outcome.value,
                    "reasons": list(piece.reasons),
                    "row_key": piece.row_key,
                    "ledger": piece.ledger,
                },
            )
        )
    events.append(
        (
            topics["reading_window_completed"],
            {
                "correlation_id": result.correlation_id,
                "pieces": len(result.pieces),
                "failed": len(result.failed_pieces),
            },
        )
    )
    return events


def answer_command(
    payload: bytes, handler: HandlerReadingWriter, topics: dict[str, str]
) -> list[tuple[str, bytes]]:
    """One command message in, the events it produces out, each as (topic, JSON bytes).

    A payload that is not a window command is answered with a typed ``reading_window_failed``
    event naming the failure, never dropped and never retried silently.
    """
    try:
        command = ModelReadingWindowCommand.model_validate_json(payload)
    except ValidationError as exc:
        fields = sorted(
            {".".join(str(p) for p in e["loc"]) or "<document>" for e in exc.errors()}
        )
        failure = {"correlation_id": "unknown", "failure": f"bad-payload:{fields}"}
        return [(topics["reading_window_failed"], json.dumps(failure).encode())]
    return [
        (topic, json.dumps(body, sort_keys=True).encode())
        for topic, body in events_of(handler.handle(command), topics)
    ]
