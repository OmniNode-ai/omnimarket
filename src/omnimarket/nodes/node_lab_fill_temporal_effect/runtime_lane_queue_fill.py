# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane queue fill's verbs (OMN-26962): the two steps the workflow runs, and the queue's load, read and settings.

queue-plan      lease this run's lines (the plan step); its answer is the launch step's stdin
queue-place     place each leased line with the remote-lane runner and settle it (the launch step)
                A line whose ticket's newest TERMINAL in the ledger store is blocked is refused, and a read that does
                not answer holds the line (OMN-28304)
queue-load      load queue lines from a file, or ``-`` for stdin, each brief carrying a ``Read at: <ISO UTC>`` line, and store
                the load time; ``--held`` stores them without making them placeable until ``--until`` (a time with a UTC
                offset), for ``--reason``; it is refused without both. A held load replaces the work only of a job it can hold
                (or a refused one); any other is named not loaded with its state. A line the runner's brief check is sure
                to refuse, or one with no Read at line, is refused here, named with its fix in the answer; the other lines are
                stored, then exit 65. A brief with ``priority: P0`` on a line of its own goes before every line without it.
                A line continuing a pull request takes its ``proves:`` labels from the ``delivers`` list of the contract
                that request's head changes; the answer names each, and each head it could not read (OMN-26961).
                Each line's ``proves:`` labels are stored as its job's delivers list; a changed list for a lane that claimed
                is refused and ends the line as ``needs-split``. A code line with a declared site gains, in its brief,
                the commit-stage ratchets of the target repository's base branch that cover the site
queue-activate  make held lines placeable (``--lane`` names them, a refused line too once its cause is fixed; none is all held)
                Before it leases, ``queue-plan`` loads through this same load one follow-up line for each merged change
                whose contract ``delivers`` list leaves a criterion of its ticket out, once per change (OMN-26961)
queue-settings  store the operator's placement settings (JSON, from a file or ``-``); placing refuses without them
queue-scope     ``--ticket``: print each open label of the ticket with the job that holds it, or NONE
queue-read      print the count per state and, with ``--reasons``, the reason of every line that is waiting or refused
queue-retire-gone-prs
                close each waiting line whose pull request merged (done) and refuse each whose request closed, the plan step's
                own read; ``--dry-run`` names them and writes nothing, ``--state-file`` reads another PR watcher state
queue-retire    ``--lane`` one stored line, ``--reason`` what replaced it: end it refused as ``retired: <reason>``; a name
                not stored, a done line and a line a lane holds claimed are refused; ``--dry-run`` changes no line

The queue and its settings are rows of the floor fill's shared store, bound from the overlay roots. An input a pass cannot
read (the CLAIM and TERMINAL rows, the settings) ends the step with exit 69 and the workflow tries it again. The fill keeps
the running lanes under the operator's ceiling; which host takes a lane, or that none does, is the runner's own admission.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import re
import shlex
import socket
import subprocess
import sys
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, cast
from uuid import NAMESPACE_URL, uuid5

import yaml
from pydantic import ValidationError

from omnimarket.handlers.floor_projection.integration_rows import (
    read_integration_publications,
)
from omnimarket.handlers.overlay_store.bus_opener import workspace_root
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.process_environment import (
    export_to_process_environment,
    process_environment,
)
from omnimarket.handlers.rsd_version import load_rsd_settings
from omnimarket.models.lane_settlement import (
    ModelOpenClaim,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    LOADER_PREFIX,
    STATE_DONE,
    STATE_LEASED,
    STATE_REFUSED,
    HandlerFloorFillWorkQueue,
    HoldError,
    NotBeforeError,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.container.container_placement_check import (
    create_handler_placement_check,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    MERGED,
    MERGED_REASON_PREFIX,
    drafts_from_config,
    named_prs,
    reader_from_config,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_lane_placement import (
    HandlerLanePlacement,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_already_met import (
    SETTINGS_DOCUMENT as READ_FIRST_DOCUMENT,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_already_met import (
    HandlerQueueAlreadyMet,
    _quoted_block,
    clone_head,
    run_unit,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_empty_endings import (
    HandlerQueueEmptyEndings,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_step_admission import (
    HandlerQueueStepAdmission,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_ticket_refusals import (
    HandlerQueueTicketRefusals,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_refused_starts import (
    HandlerRefusedStarts,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_second_reader_outcome import (
    HandlerSecondReaderOutcome,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ALREADY_MET_REASON_PREFIX,
    BLOCKED_LANE_KEY,
    AlreadyMet,
    EmptyEndings,
    LaneQueueError,
    ModelLaneQueueBounds,
    ModelLaneQueueLine,
    ModelLaneQueuePlan,
    ModelLaneQueueSettings,
    ModelLineRefusal,
    ResendGuard,
    ended_status_row,
    launch_tick,
    plan_tick,
    refusal_status_row,
    retire_gone_pr,
    retire_line,
    split_lines,
    start_until,
    task_text,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_criteria_lines import (
    TicketReader,
    contract_clones,
    merged_deliveries,
    owed_criteria_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_reading_lines import (
    owed_reading_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_second_reader_lines import (
    head_accepted,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_check import (
    HandlerPlacementCheck,
    PlacementCheckError,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    RESEND_REFUSED,
    ModelResendRuling,
    judge_resend,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    WATCHER_STATE_ENV,
    ClaimedScope,
    ConfigReader,
    HeadDeliversReader,
    _umbrella_refusals,
    base_config_reader,
    base_file_reader,
    continues_change,
    controller_kept_out_reader,
    correct_delivers,
    delivers_of,
    head_delivers_of,
    head_delivers_reader,
    open_labels,
    pass_umbrella_tickets,
    repo_checks_block,
    saved_patch_refusals,
    watcher_open_changes_reader,
    without_head_delivers,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.sent_criteria import (
    SENT_PREFIX,
    note_sent,
    sent_block,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.step_runner import (
    ENV_STEP_KEY,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.lab_fill_bounds import (
    schedule_execution_timeout,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_already_met import (
    EnumAlreadyMet,
    ModelAlreadyMetRequest,
    ModelAlreadyMetResult,
    ModelAlreadyMetSettings,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_empty_endings import (
    ModelClosing,
    ModelEmptyEndingsRequest,
    ModelEmptyEndingsSettings,
    ModelJobEnding,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_owed_criteria import (
    ModelOwedCriteriaRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_owed_readings import (
    ModelOwedReadingsRequest,
    ModelOwedReadingsSettings,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_placement_check import (
    ModelPlacementCheckLimit,
    ModelPlacementCheckLine,
    ModelPlacementCheckRequest,
    ModelPlacementCheckResult,
    ModelPlacementLook,
    ModelPlacementUnknown,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_step_admission import (
    ModelQueueStepAdmissionRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_ticket_refusals import (
    ModelQueueTicketRefusalsRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_refused_starts import (
    ModelRefusedStartsRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderDraft,
    ModelSecondReaderLimits,
    ModelSecondReaderOutcome,
    ModelSecondReaderOutcomeRequest,
    ModelSecondReaderRequest,
    ModelSecondReaderRow,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

CONTRACT = Path(__file__).with_name("contract.yaml")
VERBS = (
    "queue-plan",
    "queue-place",
    "queue-load",
    "queue-activate",
    "queue-settings",
    "queue-read",
    "queue-scope",
    "queue-retire-gone-prs",
    "queue-retire",
)
EXIT_INPUT_UNAVAILABLE = 69
#: A line the queue refuses at load: the text names each line and its fix, and none of the file is stored.
EXIT_LINE_REFUSED = 65
#: The settings row's key; a lane name starts with a letter or digit, so no line can take it.
SETTINGS_KEY = "@placement-settings"
#: Key prefix of the time a line was loaded; no lane name starts with ``@``.
LOADED_AT_PREFIX = "@loaded-at/"
#: Key prefix of a job's delivers list, a JSON list of criterion labels.
DELIVERS_PREFIX = "@delivers/"
#: A list an earlier load left while it rewrote a job: the stored text alone says what it delivers.
LIST_UNSET = "null"
_TICKET_REFUSALS = HandlerQueueTicketRefusals()
#: The outcome of a job whose delivers list someone tried to change after its CLAIM.
NEEDS_SPLIT = "needs-split"
#: Key prefix of a merged change the owed-criteria read has answered.
OWED_PREFIX = "@owed/"
OWED_READING_PREFIX = "@owed-reading/"
SECOND_READER_PREFIX = "@second-reader/"
#: The holder ``queue-scope`` names for a label no job holds.
UNHELD = "NONE"


class LoadRefusedError(Exception):
    """A load that stored its passing lines and refused the others: the answer names each, the exit is 65."""

    def __init__(self, answer: str, refused: Sequence[ModelLineRefusal]) -> None:
        super().__init__(answer)
        self.answer = answer
        self.refused = tuple(refused)


class LaneQueueInputError(Exception):
    """An input of the pass could not be read; the text names the source."""


def _status_appender(
    config: Mapping[str, Any],
    environ: Mapping[str, str],
    now: Callable[[], datetime],
    row_of: Callable[[str, str, str, datetime], str],
    kind: str,
    what: str,
) -> Callable[[str, str, str], None]:
    """Append one STATUS row (``row_of``) through the append command the step environment carries; a row the ledger
    cannot take is named on stderr and never undoes the settled line: the next pass has no row to retry."""
    write = ledger_appender(config, environ)

    def append(lane: str, ticket: str, detail: str) -> None:
        row = row_of(lane, ticket, detail, now())
        refused = write(row, str(uuid5(NAMESPACE_URL, f"onex:{kind}:{row}")))
        if refused:
            sys.stderr.write(f"lane-queue LEDGER-ROW-LOST {lane} {what}: {refused}\n")

    return append


def ledger_appender(
    config: Mapping[str, Any], environ: Mapping[str, str]
) -> Callable[[str, str], str]:
    """Appends one row under a request id through the declared append command; answers why it was not taken, else empty."""
    route = config["ledger_append"]
    # A verb run over ssh carries no step environment: the contract's own value is the fallback.
    declared = config.get("step_environment") or {}
    command = shlex.split(
        environ.get(str(route["command_env"]), "")
        or str(declared.get(str(route["command_env"]), ""))
    )
    host = (
        environ.get(str(route["host_env"]), "").strip()
        or str(declared.get(str(route["host_env"]), "")).strip()
        or socket.gethostname()
    )

    def write(row: str, request_id: str) -> str:
        if not command:
            return f"{route['command_env']} is not set"
        result = CommandLedgerAppender(
            command, str(route["lane"]), host, int(route["timeout_seconds"])
        ).append(row, request_id)
        if result.status in ("accepted", "duplicate"):
            return ""
        return f"append {result.status}: {result.message}"

    return write


def refusal_appender(
    config: Mapping[str, Any], environ: Mapping[str, str], now: Callable[[], datetime]
) -> Callable[[str, str, str], None]:
    """Append one STATUS row for a line that ended refused."""
    return _status_appender(
        config, environ, now, refusal_status_row, "queue-refused", "refused"
    )


def ended_appender(
    config: Mapping[str, Any], environ: Mapping[str, str], now: Callable[[], datetime]
) -> Callable[[str, str, str], None]:
    """Append one STATUS row (``state=queue-ended``) for a line whose lane ended with no re-send: unfinished a second
    time, or an analysis line that ended on its first TERMINAL."""
    return _status_appender(
        config, environ, now, ended_status_row, "queue-ended", "ended"
    )


def read_queue_limits(
    overlay_id: str,
    environ: Mapping[str, str],
    store: ProtocolOverlayStore | None = None,
) -> ModelLaneQueueLimits:
    """The settings store's limits, with no default: an absent, bad or unanswering record is a named refusal."""
    return load_store_setting(overlay_id, ModelLaneQueueLimits, environ, store=store)


def with_store_limits(
    config: Mapping[str, Any],
    environ: Mapping[str, str],
    store: ProtocolOverlayStore | None = None,
) -> dict[str, Any]:
    """``config`` with the operating limits of a pass that places, read from the settings store.

    ``max_parallel`` goes into its bounds; the floor and ceiling on running lanes and the queue's warning time, held or
    not, go beside them.
    """
    limits = read_queue_limits(str(config["limits_overlay"]), environ, store=store)
    return HandlerQueuePlaces().with_limits(config, limits)


#: One plan of the lane queue, with the handler that shares its places out.
plan_lines = partial(plan_tick, places=HandlerQueuePlaces())
read_refused_starts = HandlerRefusedStarts().handle

#: The most characters of rows one append carries: under the request's 65536, with room for each row's ``req`` cell.
_APPEND_CHARS = 60000


class LedgerRowBatch:
    """The STATUS rows of the lines a pass closes, appended together once its placements are done.

    One append takes about 20 s. Written one at a time, as each line was closed, they held back every start: on
    2026-12-24 11 refusal rows took 254 s and that pass placed nothing (OMN-19998).
    """

    def __init__(
        self,
        config: Mapping[str, Any],
        environ: Mapping[str, str],
        now: Callable[[], datetime],
    ) -> None:
        self._write = ledger_appender(config, environ)
        self._now = now
        self._rows: list[str] = []
        self._lock = Lock()

    def _hook(
        self, row_of: Callable[[str, str, str, datetime], str]
    ) -> Callable[[str, str, str], None]:
        def keep(lane: str, ticket: str, detail: str) -> None:
            row = row_of(lane, ticket, detail, self._now())
            with self._lock:
                self._rows.append(row)

        return keep

    def refused(self) -> Callable[[str, str, str], None]:
        """Keep one STATUS row for a line that ended refused."""
        return self._hook(refusal_status_row)

    def ended(self) -> Callable[[str, str, str], None]:
        """Keep one STATUS row (``state=queue-ended``) for a line whose lane ended with no re-send."""
        return self._hook(ended_status_row)

    def extend(self, rows: Sequence[str]) -> None:
        with self._lock:
            self._rows.extend(rows)

    def drain(self) -> tuple[str, ...]:
        """The rows kept so far, which this batch then no longer holds."""
        with self._lock:
            rows, self._rows = tuple(self._rows), []
        return rows

    def _append(self, rows: Sequence[str]) -> str:
        text = "\n".join(rows)
        return self._write(text, str(uuid5(NAMESPACE_URL, f"onex:lane-queue:{text}")))

    def flush(self) -> None:
        """Append every kept row. The ledger refuses a whole request for one bad row, so a refused batch is sent row by
        row; a row the ledger cannot take is named on stderr and never undoes the settled line."""
        chunks: list[list[str]] = []
        size = 0
        for row in self.drain():
            if not chunks or size + len(row) + 50 > _APPEND_CHARS:
                chunks.append([])
                size = 0
            chunks[-1].append(row)
            size += len(row) + 50
        for chunk in chunks:
            refused = self._append(chunk)
            if refused.startswith("append refused") and len(chunk) > 1:
                for row in chunk:
                    if alone := self._append([row]):
                        sys.stderr.write(f"lane-queue LEDGER-ROW-LOST {row}: {alone}\n")
            elif refused:
                for row in chunk:
                    sys.stderr.write(f"lane-queue LEDGER-ROW-LOST {row}: {refused}\n")


def running_holders(lanes: ModelLaneRows) -> dict[str, str]:
    """Each ticket and pull request a running remote lane holds, with that lane, by their CLAIM rows."""
    return HandlerQueuePlaces().running_holders(lanes.open_claims, lanes.running)


def running_tickets(lanes: ModelLaneRows) -> frozenset[str]:
    """The tickets the running remote lanes hold."""
    return frozenset(key for key in running_holders(lanes) if "#" not in key)


def running_prs(lanes: ModelLaneRows) -> frozenset[str]:
    """The pull requests the running remote lanes claim, as ``<repo>#<n>``."""
    return frozenset(key for key in running_holders(lanes) if "#" in key)


def already_met_row(
    line: ModelLaneQueueLine, result: ModelAlreadyMetResult, at: datetime
) -> str:
    """The STATUS row the ticket close path reads: the line ended with no job sent. It changes no ticket."""
    return (
        f"{_stamp(at)} | STATUS | lane={line.lane} | state=already-met | ticket={line.ticket}"
        f" | repo={line.repo} | head={result.head} | rsd-version={result.rsd_version}"
        f" | readings={result.readings}"
    )


def already_met_reader(
    config: Mapping[str, Any],
    environ: Mapping[str, str],
    now: Callable[[], datetime],
    registry_root: str,
) -> AlreadyMet | None:
    """The reading queue-place takes before it sends a job; None while no reading host is set.

    A settings store that does not answer, or a bad document, leaves the step off and places as before."""
    declared = config["read_first"]
    try:
        settings = load_store_setting(
            READ_FIRST_DOCUMENT,
            ModelAlreadyMetSettings,
            environ,
            default=ModelAlreadyMetSettings.model_validate(declared["defaults"]),
        )
        if not settings.host:
            return None
        rsd = load_rsd_settings(environ)
    except Exception as exc:
        # The step is off when its settings are unread.
        sys.stderr.write(f"lane-queue READ-FIRST-OFF {type(exc).__name__}: {exc}\n")
        return None
    handler = HandlerQueueAlreadyMet(
        settings=settings,
        rsd=rsd,
        command=shlex.split(str(declared["command"])),
        head_of=lambda repo: clone_head(
            registry_root, repo, int(config["pr_state"]["git_timeout_seconds"])
        ),
        run=run_unit,
    )
    write = ledger_appender(config, environ)

    def read(
        line: ModelLaneQueueLine, start_by: datetime, hold: Callable[[], bool]
    ) -> str | None:
        # The reading may take its whole limit, and the job must still be placeable after it.
        if now() + timedelta(seconds=handler.time_limit_seconds) > start_by:
            sys.stderr.write(f"lane-queue READ-FIRST {line.lane}: no time left\n")
            return None
        result = handler.handle(
            ModelAlreadyMetRequest(
                lane=line.lane,
                ticket=line.ticket,
                repo=line.repo,
                brief=line.brief,
                pr=line.pr,
            )
        )
        if result.verdict is EnumAlreadyMet.PROCEED:
            sys.stderr.write(f"lane-queue READ-FIRST {line.lane}: {result.reason}\n")
            return None
        # The reading may outlast the lease: a line another placer holds now gets no row from this step.
        if not hold():
            sys.stderr.write(
                f"lane-queue READ-FIRST {line.lane}: the lease was lost during the reading, no row\n"
            )
            return None
        row = already_met_row(line, result, now())
        refused = write(row, str(uuid5(NAMESPACE_URL, f"onex:already-met:{row}")))
        if refused:
            # A line is closed only with its receipt: with no row the job is placed as before.
            sys.stderr.write(
                f"lane-queue READ-FIRST {line.lane}: the already-met row was refused, placing: {refused}\n"
            )
            return None
        return f"{ALREADY_MET_REASON_PREFIX}: head={result.head}"

    return read


def _empty_ticket_counts(
    config: Mapping[str, Any], argv: Sequence[str], since: datetime
) -> Mapping[str, int]:
    """One read of the window's empty closing rows, for every ticket at once: how many each ticket has.

    A job may write several, so this only picks the tickets whose rows are worth reading.

    The answer is paged; a page over the byte bound is asked again at the size the node offers.
    """
    query: dict[str, Any] = {
        "query": "rows",
        "kinds": ["TERMINAL"],
        "since": _stamp(since),
        "term": "rsd-check=NO-CHANGE",
        "lines_only": True,
    }
    page_size = int(config["row_limit"])
    found: Counter[str] = Counter()
    cursor: str | None = None
    while True:
        paged = {**query, "page_size": page_size}
        if cursor:
            paged["cursor"] = cursor
        try:
            answer = _ask(config, argv, paged)
        except _AnswerTooLargeError as exc:
            if exc.over_rows or page_size <= 1:
                raise
            page_size = max(1, min(exc.offered or page_size // 2, page_size - 1))
            continue
        for line in answer["lines"]:
            cells = _cells({"raw_row": line})
            if cells.get("outcome") == "done":
                found.update(t.strip() for t in cells.get("ticket", "").split(","))
        cursor = answer.get("next_cursor")
        if not cursor:
            return found


def _job_endings(
    rows: Sequence[Mapping[str, Any]],
    brief_of: Callable[[str, datetime | None], str | None],
) -> tuple[ModelJobEnding, ...]:
    """A ticket's endings, newest first: one a job, which is a lane's CLAIM and every TERMINAL it wrote after it."""
    claims: dict[str, tuple[datetime, str]] = {}
    closed: dict[tuple[str, datetime | None], ModelJobEnding] = {}
    # At one second a CLAIM sorts before the TERMINAL that closes it.
    for row in sorted(rows, key=lambda r: (_row_time(r), r["row_type"] != "CLAIM")):
        lane, at = str(row["row_lane"]), _row_time(row)
        cells = _cells(row)
        if row["row_type"] == "CLAIM":
            claims[lane] = (at, cells.get("delivers", ""))
            continue
        claimed_at, delivers = claims.get(lane, (None, ""))
        earlier = closed.get((lane, claimed_at))
        closed[(lane, claimed_at)] = ModelJobEnding(
            lane=lane,
            ended_at=at,
            outcome=cells.get("outcome", ""),
            rsd_check=cells.get("rsd-check", ""),
            other_closings=()
            if earlier is None
            else (
                *earlier.other_closings,
                ModelClosing(outcome=earlier.outcome, rsd_check=earlier.rsd_check),
            ),
            labels=tuple(
                label.strip() for label in delivers.split(",") if label.strip()
            ),
            criteria=brief_of(lane, claimed_at),
        )
    return tuple(sorted(closed.values(), key=lambda j: j.ended_at, reverse=True))


def empty_endings_reader(
    config: Mapping[str, Any],
    environ: Mapping[str, str],
    now: Callable[[], datetime],
    queue: HandlerFloorFillWorkQueue,
) -> EmptyEndings | None:
    """What queue-place asks before it sends a line; None while the store holds no whole record of the rule.

    Each line asked about has its quoted block noted first. The ledger is read once for the pass and once more for
    each ticket with enough empty endings in it. A read or a note that fails, is cut short or runs past the last moment
    a placement may start sends the line.
    """
    try:
        settings = load_store_setting(
            str(config["empty_endings_overlay"]),
            ModelEmptyEndingsSettings,
            environ,
            default=ModelEmptyEndingsSettings(),
        )
    except Exception as exc:
        # The step is off when its settings are unread.
        sys.stderr.write(f"lane-queue EMPTY-ENDINGS-OFF {type(exc).__name__}: {exc}\n")
        return None
    in_a_row, lookback = settings.endings_in_a_row, settings.lookback_seconds
    if in_a_row is None or lookback is None:
        return None
    rows_config = config["lane_rows"]
    argv = [
        *shlex.split(environ.get(str(rows_config["command_env"]), "")),
        *map(str, rows_config["command_args"]),
    ]
    reads = BoundedSemaphore(int(rows_config["max_parallel_reads"]))
    first = Lock()
    counts: list[Mapping[str, int] | str] = []
    handler = HandlerQueueEmptyEndings()

    def bounded(start_by: datetime) -> dict[str, Any]:
        """The read's settings, its time limit cut to what is left before ``start_by``."""
        left = int(
            min((start_by - now()).total_seconds(), rows_config["timeout_seconds"])
        )
        if left < 1:
            raise LaneQueueInputError("no time is left to read")
        return {**rows_config, "timeout_seconds": left}

    def brief_of(
        ticket: str, lane: str, claimed_at: datetime | None, asking: str
    ) -> str | None:
        # The asking line's own name holds its own brief now, never an earlier job's: only its notes answer for it.
        if lane == asking or queue.document(SENT_PREFIX + lane) is not None:
            return sent_block(queue, lane, claimed_at) if claimed_at else None
        if not (brief := _brief_of(queue, lane)):
            return None
        return _quoted_block(ticket, brief) or None

    def judged(line: ModelLaneQueueLine, start_by: datetime) -> str | None:
        since = now() - timedelta(seconds=lookback)
        waiting = ModelEmptyEndingsRequest(
            ticket=line.ticket,
            labels=delivers_of(line.brief),
            criteria=_quoted_block(line.ticket, line.brief),
            continues=named_prs(line.pr, line.brief),
            in_a_row=in_a_row,
        )
        # Before any ending is looked for: a later job can only be judged against what this send noted.
        keep = timedelta(seconds=lookback)
        note_sent(queue, line.lane, waiting.criteria, now(), keep)
        if handler.handle(waiting).exempt:
            return None
        with first:
            if not counts:
                try:
                    counts.append(_empty_ticket_counts(bounded(start_by), argv, since))
                except LaneQueueInputError as exc:
                    counts.append(str(exc))
        found = counts[0]
        if isinstance(found, str):
            raise LaneQueueInputError(found)
        if found.get(line.ticket, 0) < in_a_row:
            return None
        with reads:
            asked = bounded(start_by)
            query = {
                "query": "rows",
                "kinds": ["CLAIM", "TERMINAL"],
                "ticket": line.ticket,
                "since": _stamp(since),
                "limit": int(rows_config["row_limit"]),
            }
            rows = _ask(asked, argv, query)["rows"]
        endings = _job_endings(
            rows,
            lambda lane, claimed_at: brief_of(line.ticket, lane, claimed_at, line.lane),
        )
        if now() > start_by:
            raise LaneQueueInputError("the read ran past the last placement time")
        result = handler.handle(waiting.model_copy(update={"endings": endings}))
        return result.refusal or None

    def asked_of(line: ModelLaneQueueLine, start_by: datetime) -> str | None:
        try:
            return judged(line, start_by)
        except Exception as exc:
            # Everything unknown sends the line.
            sys.stderr.write(
                f"lane-queue EMPTY-ENDINGS {line.lane}: not judged, sent: {exc}\n"
            )
            return None

    return asked_of


def _newest_ticket_terminal(
    config: Mapping[str, Any],
    argv: Sequence[str],
    ticket: str,
    since: datetime,
    limit: int,
) -> dict[str, Any] | None:
    """The newest TERMINAL row of ``ticket`` since ``since`` in the ledger store, or None when the store holds none.

    It asks with a ``limit``, which the store answers with its newest matching rows; a paged read over the whole
    lookback is refused for its row count. The store's ticket filter also returns rows that only mention the ticket,
    so a row counts by its ``ticket=`` cell. A cut answer with none of the ticket's rows is not an answer.
    """
    query: dict[str, Any] = {
        "query": "rows",
        "kinds": ["TERMINAL"],
        "ticket": ticket,
        "since": _stamp(since),
    }
    while True:
        try:
            answer = _ask(config, argv, {**query, "limit": limit}, cut_ok=True)
        except _AnswerTooLargeError as exc:
            if exc.over_rows or limit <= 1:
                raise
            limit = max(1, min(exc.offered or limit // 2, limit - 1))
            continue
        own = [r for r in answer["rows"] if _cells(r).get("ticket") == ticket]
        if own:
            return cast(dict[str, Any], max(own, key=_row_time))
        if answer["truncated"]:
            raise LaneQueueInputError(
                f"lane-rows: the newest {limit} matching rows hold none of {ticket}"
            )
        return None


def resend_reader(
    config: Mapping[str, Any],
    environ: Mapping[str, str],
    now: Callable[[], datetime],
) -> ResendGuard:
    """What queue-place asks first about each line: is its ticket's newest TERMINAL blocked (OMN-28304).

    The rows come from the work-ledger query node alone. A read that gives no whole answer holds the
    line, uncounted, with the reason it failed."""
    rows_config = config["lane_rows"]
    command = shlex.split(environ.get(str(rows_config["command_env"]), ""))
    argv = [*command, *map(str, rows_config["command_args"])]
    lookback = timedelta(seconds=int(config["resend_block"]["lookback_seconds"]))
    row_limit = int(config["resend_block"]["row_limit"])
    pool_host = str(config["bounds"]["pool_host"])
    reads = BoundedSemaphore(int(rows_config["max_parallel_reads"]))

    def ruled(line: ModelLaneQueueLine, start_by: datetime) -> ModelResendRuling | None:
        try:
            if not command:
                raise LaneQueueInputError(f"{rows_config['command_env']} is not set")
            with reads:
                left = int(
                    min(
                        (start_by - now()).total_seconds(),
                        rows_config["timeout_seconds"],
                    )
                )
                if left < 1:
                    raise LaneQueueInputError("no time is left to read")
                newest = _newest_ticket_terminal(
                    {**rows_config, "timeout_seconds": left},
                    argv,
                    line.ticket,
                    now() - lookback,
                    row_limit,
                )
            if newest is None:
                return None
            return judge_resend(
                line.brief,
                line.ticket,
                line.repo,
                line.host,
                pool_host,
                {"lane": str(newest["row_lane"]), **_cells(newest)},
            )
        except Exception as exc:
            # Everything unknown holds the line.
            reason = f"resend-unread: {type(exc).__name__}: {exc}"
            sys.stderr.write(f"lane-queue RESEND-UNREAD {line.lane}: {reason}\n")
            return ModelResendRuling(outcome="held-resend-unread", reason=reason)

    return ruled


def load_queue_config(registry_root: str) -> dict[str, Any]:
    document = cast(dict[str, Any], yaml.safe_load(CONTRACT.read_text()))
    values: dict[str, str] = {"registry_root": registry_root, "home": str(Path.home())}

    def filled(value: object) -> object:
        if isinstance(value, str):
            return value.format(**values)
        if isinstance(value, list):
            return [filled(item) for item in value]
        if isinstance(value, dict):
            return {key: filled(item) for key, item in value.items()}
        return value

    loaded = cast(dict[str, Any], filled(document["lane_queue"]))
    # The step environment of the scheduled steps: the append command's fallback for a verb run over ssh.
    # A placeholder this verb does not fill (the schedule's own) reads empty: only the append command is used.
    unfilled = defaultdict(str, values)
    loaded["step_environment"] = {
        key: str(text).format_map(unfilled)
        for key, text in document["lab_fill_temporal"]["step_environment"].items()
    }
    return loaded


#: The remote-lane runner's text for a lane that died, and the TERMINAL outcomes that name a finished lane.
_CRASH_TEXT = "ended status=crashed"
_FINISHED_OUTCOMES = frozenset({"done", "handed-off", "blocked"})
#: Outcomes that leave a fix unmerged: the lane ended, and its line is sent again (``partial`` and ``needs-pr-open`` on their
#: own word, ``died`` when it ended with no result, ``failed`` only when the runner names a lane error, which is not the crash text, or an engine that never ran).
_UNFINISHED_OUTCOMES = frozenset({"partial", "needs-pr-open", "died"})
_LANE_ERROR_TEXT = "ended status=lane-error"
#: The runner's text for a lane whose engine never ran: the host failed it before it could start (OMN-26673).
_NEVER_RAN_TEXT = "engine_rc=None"
_NOTE_CELLS = ("blocker", "pr", "repo", "branch", "worktree", "host", "body")
_NOTE_LIMIT = 1200
_ROW_LIMIT = 2400
#: What a blocked TERMINAL's blocker or closing text says when a commit hook or gate stopped the lane.
_HOOK_OR_GATE = re.compile(r"\bhook(?:s\b|\b|=)|\bgates?\b", re.IGNORECASE)
#: Words that leave the block with a person: such a lane is never sent again by itself.
_PERSON_BLOCK = re.compile(
    r"\b(?:needs?|awaits?|awaiting)[- ](?:(?:a|an|one|the)[- ])?(?:[\w']+[- ]){0,2}(?:decision|ruling|approval)\b"
    r"|\bdecision[- ](?:needed|required)\b|\bconsent\b|\bOPERATOR-CONSENT\b|\bruling\b|\boperator\b",
    re.IGNORECASE,
)
#: Words that name a patch the lane saved; a ``worktree=kept:`` cell names saved work too.
_SAVED_PATCH = re.compile(
    r"\.patch\b|\bpatch\b[^|;]{0,40}\b(?:saved|under|beside|at|on)\b|\b(?:saved|staged)\b[^|;]{0,20}\bpatch\b",
    re.IGNORECASE,
)
#: The layout of a kept hour; a hour kept in another layout is read again.
_DIGEST_SHAPE = 12


class ModelLaneRows(NamedTuple):
    """The lanes of the lookback: every one that wrote a CLAIM, and the remote lanes among them with no TERMINAL yet."""

    claimed: frozenset[str]
    running: frozenset[str]
    #: Each lane's newest CLAIM and newest TERMINAL time, and the lanes whose newest TERMINAL reads as a crash.
    claim_at: Mapping[str, datetime] = {}
    terminal_at: Mapping[str, datetime] = {}
    crashed: frozenset[str] = frozenset()
    #: For each lane in ``crashed``: why its line is reopened (``crashed`` or ``ended-<outcome>``) and the paragraph its
    #: TERMINAL row gives the re-sent brief.
    why: Mapping[str, str] = {}
    notes: Mapping[str, Mapping[str, str]] = {}
    #: For a lane whose newest ``status=no-host`` STATUS row was read: the admission reason that row carries.
    no_host: Mapping[str, str] = {}
    #: For a lane a host refused to start (``HandlerRefusedStarts``): that refusal's stamp and status.
    host_state: Mapping[str, tuple[datetime, str]] = {}
    #: For a lane its runner refused on the host before any CLAIM: the newest refusal's stamp, exit code and words.
    runner_refused: Mapping[str, tuple[datetime, int, str]] = {}
    #: The remote lanes whose newest CLAIM no TERMINAL has closed, with the host and run each names.
    open_claims: tuple[ModelOpenClaim, ...] = ()
    #: The newest CLAIM of every remote lane of the lookback that names a host, closed or not.
    remote_claims: tuple[ModelOpenClaim, ...] = ()
    #: The tickets named by a CLAIM with no TERMINAL of its lane at or after it.
    claimed_tickets: frozenset[str] = frozenset()

    def crashed_after_claim(
        self, now: datetime, lookback_seconds: int
    ) -> dict[str, datetime]:
        """The lanes whose crash is the last word: a TERMINAL newer than every CLAIM, inside the lookback."""
        oldest = now - timedelta(seconds=lookback_seconds)
        return {
            lane: self.terminal_at[lane]
            for lane in self.crashed
            if self.terminal_at[lane] > self.claim_at.get(lane, oldest)
            and self.terminal_at[lane] > oldest
        }


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


#: Every STATUS row the plan reads carries this cell, so a STATUS read narrowed to it leaves out writers whose rows
#: hold nothing the plan reads (OMN-28003).
_STATUS_CELL = " | status="
#: The ledger node's two refusals of an answer too large to send (its byte bound, its row bound), and the limit it offers.
_OVER_BYTES = re.compile(r"against the bound of \d+ bytes")
_OVER_ROWS = re.compile(r"the read would take over \d+ rows")
_OFFERED_LIMIT = re.compile(r"set limit=(\d+)")


class _AnswerTooLargeError(LaneQueueInputError):
    """The reader refused a query for its size; a narrower one can be asked."""

    def __init__(self, message: str, said: str) -> None:
        super().__init__(message)
        found = _OFFERED_LIMIT.search(said)
        self.over_rows = _OVER_ROWS.search(said) is not None
        self.offered = int(found[1]) if found else None


def _ask(
    config: Mapping[str, Any],
    argv: Sequence[str],
    query: Mapping[str, Any],
    *,
    cut_ok: bool = False,
) -> dict[str, Any]:
    """One query's answer; an answer that is not whole refuses, unless the caller takes one cut to its limit."""
    try:
        done = subprocess.run(
            argv,
            input=json.dumps(query),
            capture_output=True,
            text=True,
            timeout=int(config["timeout_seconds"]),
            check=False,
        )
        if done.returncode != 0:
            said = (done.stderr.strip().splitlines() or ["no output"])[-1]
            message = f"lane-rows: exit={done.returncode} {said[:200]}"
            if _OVER_BYTES.search(said) or _OVER_ROWS.search(said):
                raise _AnswerTooLargeError(message, said)
            raise LaneQueueInputError(message)
        answer = json.loads(done.stdout)
        if answer["status"] != "ok" or (answer["truncated"] and not cut_ok):
            raise LaneQueueInputError(
                f"lane-rows: status={answer['status']} truncated={answer['truncated']}"
            )
        return cast(dict[str, Any], answer)
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError) as exc:
        raise LaneQueueInputError(f"lane-rows: {type(exc).__name__}") from exc


def _window_query(
    since: datetime, until: datetime, kinds: Sequence[str]
) -> dict[str, Any]:
    return {
        "query": "rows",
        "kinds": list(kinds),
        "since": _stamp(since),
        "until": _stamp(until),
    }


def _rows_between(
    config: Mapping[str, Any], argv: Sequence[str], since: datetime, until: datetime
) -> list[dict[str, Any]]:
    """The CLAIM, TERMINAL and STATUS rows of one window.

    A window refused for its size is read again with CLAIM and TERMINAL apart from STATUS (OMN-28003). Those two still
    refuse the pass when they are not whole; the STATUS rows are read by ``_status_rows``.
    """
    limit = int(config["row_limit"])
    try:
        joint = _window_query(since, until, ("CLAIM", "TERMINAL", "STATUS"))
        return cast(
            list[dict[str, Any]],
            _ask(config, argv, {**joint, "limit": limit})["rows"],
        )
    except _AnswerTooLargeError:
        apart = _window_query(since, until, ("CLAIM", "TERMINAL"))
        closing = _ask(config, argv, {**apart, "limit": limit})["rows"]
        return [*closing, *_status_rows(config, argv, since, until)]


def _status_rows(
    config: Mapping[str, Any],
    argv: Sequence[str],
    since: datetime,
    until: datetime,
    kinds: Sequence[str] = ("STATUS",),
    term: str = _STATUS_CELL,
) -> list[dict[str, Any]]:
    """The rows of a window that carry ``term`` (by default the STATUS rows with a ``status=`` cell), read page by page.

    A page over the byte bound is asked again smaller. A range that no page size can read is read as two halves, down to
    one second; a second still too large is left out and named on stderr, so it never refuses the pass.
    """
    query = {
        **_window_query(since, until, kinds),
        "term": term,
    }
    page_size = int(config["row_limit"])
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        paged = {**query, "page_size": page_size}
        if cursor:
            paged["cursor"] = cursor
        try:
            answer = _ask(config, argv, paged)
        except _AnswerTooLargeError as exc:
            if exc.over_rows or page_size <= 1:
                return _status_halves(config, argv, since, until, exc, kinds, term)
            page_size = max(1, min(exc.offered or page_size // 2, page_size - 1))
            continue
        rows.extend(answer["rows"])
        cursor = answer.get("next_cursor")
        if not cursor:
            return rows


def _status_halves(
    config: Mapping[str, Any],
    argv: Sequence[str],
    since: datetime,
    until: datetime,
    refused: LaneQueueInputError,
    kinds: Sequence[str],
    term: str,
) -> list[dict[str, Any]]:
    # Both bounds of a ledger read are inclusive and rows are stamped to the second, so the halves share no second.
    first, last = int(since.timestamp()), int(until.timestamp())
    if first >= last:
        sys.stderr.write(
            f"lane-rows: {','.join(kinds)} rows of {_stamp(since)} not read: {refused}\n"
        )
        return []
    middle = (first + last) // 2
    return [
        row
        for low, high in ((first, middle), (middle + 1, last))
        for row in _status_rows(
            config,
            argv,
            datetime.fromtimestamp(low, UTC),
            datetime.fromtimestamp(high, UTC),
            kinds,
            term,
        )
    ]


class ProtocolWindowCache(Protocol):
    """The fill's shared store, where a read hour's digest is kept for the next plan, on whichever host it runs."""

    def document(self, item: str) -> str | None: ...

    def put_document(self, item: str, text: str) -> None: ...


def _digest(rows: Sequence[Mapping[str, Any]], marker: str) -> dict[str, Any]:
    """What the plan keeps of one window: each CLAIM's lane, stamp and remote flag, each TERMINAL's lane, stamp, the
    reason its line is reopened (empty when it is not) and the note the re-sent brief takes from it."""
    return {
        "marker": marker,
        "shape": _DIGEST_SHAPE,
        "claims": [
            [
                str(r["row_lane"]),
                _stamp_of(r),
                marker in str(r["raw_row"]),
                [cells.get(key, "") for key in ("host", "run", "ticket", "pr")],
            ]
            for r in rows
            if r["row_type"] == "CLAIM"
            for cells in [_cells(r)]
        ],
        "claim_tickets": [
            [str(r["row_lane"]), _stamp_of(r), named]
            for r in rows
            if r["row_type"] == "CLAIM"
            for cells in [_cells(r)]
            for named in [cells.get("ticket") or cells.get("tickets", "")]
            if named
        ],
        "terminals": [
            [
                str(r["row_lane"]),
                _stamp_of(r),
                _end_why(r),
                dict(_end_note(r)) if _crashed(r) else {},
            ]
            for r in rows
            if r["row_type"] == "TERMINAL"
        ],
        "no_host": [
            [str(r["row_lane"]), _stamp_of(r), reason]
            for r in rows
            if r["row_type"] == "STATUS"
            for cells in [_cells(r)]
            for reason in [cells.get("reason", "")]
            if cells.get("status") == "no-host" and reason
        ],
        "starts": read_refused_starts(
            ModelRefusedStartsRequest(
                rows=[
                    (str(r["row_lane"]), _stamp_of(r), str(r["raw_row"]))
                    for r in rows
                    if r["row_type"] == "STATUS"
                ]
            )
        ).kept,
        "runner_refused": [
            [
                str(r["row_lane"]),
                _stamp_of(r),
                int(cells["exit"]),
                _refusal_lines(str(r["raw_row"]), cells),
            ]
            for r in rows
            if r["row_type"] == "STATUS"
            for cells in [_cells(r)]
            if cells.get("status")
            and cells.get("host") == "none"
            and cells.get("exit", "").isdigit()
            and cells["exit"] not in ("0", "75")
        ],
    }


def _refusal_lines(raw: str, cells: Mapping[str, str]) -> str:
    """What the runner printed when it refused a line on its host, one statement a line, as a placement's output reads."""
    said = raw.rsplit(" | ", 1)[-1].split("; ")
    return "\n".join([*said, f"status={cells['status']} exit={cells['exit']}"])


def _stamp_of(row: Mapping[str, Any]) -> str:
    return str(
        row.get("row_timestamp") or str(row["raw_row"]).split(" | ", 1)[0]
    ).strip()


def _window_key(start: datetime) -> str:
    """The cache key of the hour; it starts with ``@``, which no lane name does."""
    return f"@lane-rows/{_stamp(start)}"


def _cached_digest(
    cache: ProtocolWindowCache | None, start: datetime, marker: str
) -> dict[str, Any] | None:
    if cache is None:
        return None
    try:
        text = cache.document(_window_key(start))
        found = None if text is None else json.loads(text)
    except (ValueError, RuntimeError):
        return None
    if not isinstance(found, dict) or (
        found.get("marker") != marker or found.get("shape") != _DIGEST_SHAPE
    ):
        return None
    return cast(dict[str, Any], found)


def lane_rows(
    config: Mapping[str, Any],
    since: datetime,
    until: datetime,
    environ: Mapping[str, str],
    cache: ProtocolWindowCache | None = None,
) -> ModelLaneRows:
    """The lanes that claimed and the remote lanes still running between the two, read over the bus window by window.

    The windows are the clock's own ``window_seconds`` slots, so the same slot is the same read on every run (the first reaches back to the start of
    the slot ``since`` falls in, never short of it). A slot that ended more than
    ``seal_seconds`` ago is read once and its digest kept in ``cache``; the next plan reads the open slots only. A slot
    that was read when another was refused stays kept, so the retry reads the one that failed.
    """
    command = shlex.split(environ.get(str(config["command_env"]), ""))
    if not command:
        raise LaneQueueInputError(f"lane-rows: {config['command_env']} is not set")
    argv = [*command, *map(str, config["command_args"])]
    marker = str(config["remote_lane_cell"])
    step = int(config["window_seconds"])
    seal = timedelta(seconds=int(config["seal_seconds"]))
    first = int(since.timestamp()) // step * step
    starts = [
        datetime.fromtimestamp(at, UTC)
        for at in range(first, int(until.timestamp()), step)
    ]

    def sealed(start: datetime) -> bool:
        return start + timedelta(seconds=step) <= until - seal

    digests: dict[datetime, dict[str, Any]] = {}
    unread: list[datetime] = []
    for start in starts:
        found = _cached_digest(cache, start, marker) if sealed(start) else None
        if found is None:
            unread.append(start)
        else:
            digests[start] = found

    def read(start: datetime) -> dict[str, Any] | LaneQueueInputError:
        end = min(start + timedelta(seconds=step), until)
        try:
            return _digest(_rows_between(config, argv, start, end), marker)
        except LaneQueueInputError as exc:
            return exc

    refused: LaneQueueInputError | None = None
    with ThreadPoolExecutor(
        max(1, min(len(unread), int(config["max_parallel_reads"])))
    ) as pool:
        pending = {pool.submit(read, start): start for start in unread}
        # Each slot is kept the moment it is read: a plan the start deadline ends mid-lookback leaves the slots it read, so
        # the next run is warmer instead of cold again.
        for done in as_completed(pending):
            start, answer = pending[done], done.result()
            if isinstance(answer, LaneQueueInputError):
                refused = refused or answer
                continue
            digests[start] = answer
            if cache is not None and sealed(start):
                try:
                    cache.put_document(_window_key(start), json.dumps(answer))
                except RuntimeError as exc:
                    sys.stderr.write(
                        f"lane-rows: hour {_stamp(start)} not kept: {exc}\n"
                    )
    if refused is not None:
        raise refused
    alive_since = until - timedelta(seconds=int(config["running_life_seconds"]))

    claims = [
        {"row_lane": lane, "row_timestamp": stamp, "raw_row": marker if remote else ""}
        for start in starts
        for lane, stamp, remote, _ in digests[start]["claims"]
    ]
    terminals = [
        {"row_lane": lane, "row_timestamp": stamp, "why": why, "note": note}
        for start in starts
        for lane, stamp, why, note in digests[start]["terminals"]
    ]
    ended = {str(row["row_lane"]) for row in terminals}
    claim_at = _newest(claims)
    terminal_at = _newest(terminals)
    newest_terminal = {
        lane: row
        for row in sorted(terminals, key=_row_time)
        for lane in [str(row["row_lane"])]
    }
    no_host = {
        lane: reason
        for stamp, lane, reason in sorted(
            (stamp, lane, reason)
            for start in starts
            for lane, stamp, reason in digests[start]["no_host"]
        )
    }
    starts_said = read_refused_starts(
        ModelRefusedStartsRequest(
            rows=[row for start in starts for row in digests[start]["starts"]],
            claim_at=claim_at,
            refusal_exit=config["refused_start_exit"],
            refusal_code=config["refused_start_code"],
        )
    )
    runner_refused = {
        lane: (at, code, said)
        for at, lane, code, said in sorted(
            (_row_time({"row_timestamp": stamp}), lane, code, said)
            for start in starts
            for lane, stamp, code, said in digests[start]["runner_refused"]
        )
    }
    claimed = frozenset(str(row["row_lane"]) for row in claims)
    newest_claim = {
        lane: (at, host, run, ticket, pr)
        for at, lane, host, run, ticket, pr in sorted(
            (_row_time({"row_timestamp": stamp}), lane, *place)
            for start in starts
            for lane, stamp, remote, place in digests[start]["claims"]
            if remote
        )
    }
    claimed_tickets = frozenset(
        ticket.strip()
        for start in starts
        for lane, stamp, named in digests[start]["claim_tickets"]
        if lane not in terminal_at
        or terminal_at[lane] < _row_time({"row_timestamp": stamp})
        for ticket in named.split(",")
    )
    remote = {
        str(row["row_lane"])
        for row in claims
        if row["raw_row"] and _may_run(row, alive_since)
    }
    return ModelLaneRows(
        claimed=claimed - starts_said.unclaimed,
        running=frozenset(remote - ended),
        claim_at=claim_at,
        terminal_at=terminal_at,
        crashed=frozenset(lane for lane, row in newest_terminal.items() if row["why"]),
        why={lane: row["why"] for lane, row in newest_terminal.items() if row["why"]},
        notes={
            lane: row["note"] for lane, row in newest_terminal.items() if row["why"]
        },
        no_host=no_host,
        host_state=starts_said.host_state,
        runner_refused=runner_refused,
        open_claims=tuple(
            ModelOpenClaim(lane=lane, at=at, host=host, run=run, ticket=ticket, pr=pr)
            for lane, (at, host, run, ticket, pr) in newest_claim.items()
            if run and not terminal_at.get(lane, at) > at
        ),
        remote_claims=tuple(
            ModelOpenClaim(lane=lane, at=at, host=host, run=run, ticket=ticket, pr=pr)
            for lane, (at, host, run, ticket, pr) in newest_claim.items()
            if host
        ),
        claimed_tickets=claimed_tickets,
    )


def _row_time(row: Mapping[str, Any]) -> datetime:
    """A row's stamp; one that cannot be read sorts first and so is never the newest."""
    stamp = str(
        row.get("row_timestamp") or str(row.get("raw_row", "")).split(" | ", 1)[0]
    )
    try:
        return datetime.strptime(stamp.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=UTC
        )
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


def _newest(rows: Sequence[Mapping[str, Any]]) -> dict[str, datetime]:
    newest: dict[str, datetime] = {}
    for row in rows:
        lane = str(row["row_lane"])
        newest[lane] = max(
            newest.get(lane, datetime.min.replace(tzinfo=UTC)), _row_time(row)
        )
    return newest


def _cells(row: Mapping[str, Any]) -> dict[str, str]:
    """The ``key=value`` cells of a ledger row's text, the first of each key."""
    cells: dict[str, str] = {}
    for cell in str(row["raw_row"]).split(" | "):
        key, sep, value = cell.partition("=")
        if sep and key.strip() and key.strip() not in cells:
            cells[key.strip()] = value.strip()
    return cells


def _end_why(row: Mapping[str, Any]) -> str:
    """Why a TERMINAL reopens its lane's line: ``crashed`` (the runner's crash text, no finished outcome),
    ``ended-partial`` / ``ended-needs-pr-open`` (a lane that left its work unmerged), ``ended-failed`` (the runner's lane
    error) or ``ended-blocked`` (a hook or gate stopped it and it saved its work); empty for every other TERMINAL.

    The ledger rows the fill reads carry ``row_type``, ``row_lane`` and ``raw_row`` (and sometimes ``row_timestamp``),
    not parsed cells, so the outcome is read from the row text the way the lane result sweep reads its cells.
    """
    raw = str(row["raw_row"])
    outcome = _cells(row).get("outcome", "").lower()
    if _CRASH_TEXT in raw and outcome not in _FINISHED_OUTCOMES:
        return "crashed"
    if outcome in _UNFINISHED_OUTCOMES:
        return f"ended-{outcome}"
    if outcome == "failed" and (_LANE_ERROR_TEXT in raw or _NEVER_RAN_TEXT in raw):
        return "ended-failed"
    if outcome == "blocked" and _gate_blocked_with_saved_work(raw):
        return "ended-blocked"
    return ""


def _block_text(raw: str) -> str:
    """What stopped the lane: its ``blocker=`` cell and the row's closing free text."""
    cells = _cells({"raw_row": raw})
    last = raw.rsplit(" | ", 1)[-1]
    closing = "" if re.match(r"[\w-]+=", last) else last
    return " ".join(part for part in (cells.get("blocker", ""), closing) if part)


def _gate_blocked_with_saved_work(raw: str) -> bool:
    """A hook or gate block, not one waiting on a person, that names a saved patch or a kept worktree."""
    said = _block_text(raw)
    if not _HOOK_OR_GATE.search(said) or _PERSON_BLOCK.search(said):
        return False
    kept = _cells({"raw_row": raw}).get("worktree", "").startswith("kept:")
    return kept or bool(_SAVED_PATCH.search(raw))


def _crashed(row: Mapping[str, Any]) -> bool:
    """Whether a TERMINAL ends its lane without the work finished, so its line is sent again."""
    return bool(_end_why(row))


def _end_note(row: Mapping[str, Any]) -> Mapping[str, str]:
    """What the re-sent brief takes from a TERMINAL row: its blocker, pr, repo, branch and body cells, else the row text.

    A blocked row gives the lane it names, what stopped it and the whole row, without the writer's ``principal=`` cell.
    """
    cells = _cells(row)
    if _end_why(row) == "ended-blocked":
        raw = str(row["raw_row"])
        kept = " | ".join(c for c in raw.split(" | ") if not c.startswith("principal="))
        note = {
            BLOCKED_LANE_KEY: cells.get("lane", ""),
            "blocker": _block_text(raw)[:_NOTE_LIMIT],
            "TERMINAL": kept[:_ROW_LIMIT],
        }
        if cells.get("pr"):
            note["pr"] = cells["pr"]
        return note
    named = {key: cells[key] for key in _NOTE_CELLS if cells.get(key)}
    if named:
        return {key: value[:_NOTE_LIMIT] for key, value in named.items()}
    return {"row": str(row["raw_row"])[:_NOTE_LIMIT]}


def _may_run(row: Mapping[str, Any], alive_since: datetime) -> bool:
    """Whether a CLAIM is young enough for its lane to be running; a row whose stamp cannot be read counts as running."""
    stamp = str(
        row.get("row_timestamp") or str(row.get("raw_row", "")).split(" | ", 1)[0]
    )
    try:
        claimed_at = datetime.strptime(stamp.strip(), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return True
    return claimed_at.replace(tzinfo=UTC) >= alive_since


def placement_settings(queue: HandlerFloorFillWorkQueue) -> ModelLaneQueueSettings:
    stored = queue.document(SETTINGS_KEY)
    if stored is None:
        raise LaneQueueInputError(
            "placement-settings: the queue's store holds none; write them with queue-settings"
        )
    try:
        return ModelLaneQueueSettings.model_validate_json(stored)
    except ValidationError as exc:
        raise LaneQueueInputError("placement-settings: the stored row is bad") from exc


def store_secrets(
    config: Mapping[str, Any], settings: ModelLaneQueueSettings
) -> dict[str, str]:
    """The named secrets of the runner's brief check, read by reference from the secret store under this host's identity."""
    from omnibase_infra.runtime.models.model_secret_resolver_config import (
        ModelSecretResolverConfig,
    )

    from omnimarket.inference.secret_store_resolver import (
        secret_store_from_resolver_config,
    )

    wanted = set(config["identity_env"])
    # A host with no identity file (the lab CronJob) carries the identity in its environment already.
    identity_file = Path(str(config["identity_env_file"]))
    for raw in (
        identity_file.read_text().splitlines() if identity_file.is_file() else ()
    ):
        name, _, value = raw.strip().removeprefix("export ").partition("=")
        if name in wanted:
            export_to_process_environment(name, value.strip().strip("'\""))
    folder = settings.secret_folder.rstrip("/")
    store = secret_store_from_resolver_config(
        ModelSecretResolverConfig.model_validate(
            {
                "enable_convention_fallback": False,
                "mappings": [
                    {
                        "logical_name": name,
                        "source": {
                            "source_type": "infisical",
                            "source_path": f"{folder}/{name}",
                        },
                    }
                    for name in settings.secret_names
                ],
            }
        )
    )
    out: dict[str, str] = {}
    for name in settings.secret_names:
        value = (asyncio.run(store.get_secret(name)) or "").strip()
        if not value:
            raise LaneQueueInputError(f"secret-store: {name} has no value")
        out[name] = value
    return out


def start_look(
    config: Mapping[str, Any], environ: Mapping[str, str], run_id: str
) -> Any:
    """The look at each finished job text (OMN-28621), or None: whatever fails here, the pass goes on."""
    try:
        from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_start_look import (
            HandlerStartLook,
        )

        declared = config["start_look"]
        return HandlerStartLook().for_run(
            Path(str(config["task_dir"])) / str(declared["rows_file"]),
            environ,
            run_id,
        )
    except Exception as exc:
        sys.stderr.write(f"lane-queue START-LOOK off: {type(exc).__name__}: {exc}\n")
        return None


#: One leased line's placer, held by the placement handler.
runner_placer = HandlerLanePlacement().handle
second_reader_outcome = HandlerSecondReaderOutcome().handle
admit_step = HandlerQueueStepAdmission().handle


def _brief_of(queue: HandlerFloorFillWorkQueue, lane: str) -> str:
    """The stored line's brief cell, or empty."""
    return _brief_in(queue.document(lane))


def _brief_in(text: str | None) -> str:
    """The brief cell of a stored line, or empty."""
    cells = (text or "").split("\t")
    return cells[5].replace("\\n", "\n") if len(cells) > 5 else ""


def _recent_lanes(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: datetime,
) -> ModelLaneRows:
    bounds = ModelLaneQueueBounds.model_validate(config["bounds"])
    until = now + timedelta(minutes=1)
    since = until - timedelta(seconds=bounds.claim_lookback_seconds)
    return lane_rows(config["lane_rows"], since, until, env, cache=queue)


def _stored_delivers(
    queue: HandlerFloorFillWorkQueue, lane: str
) -> tuple[str, ...] | None:
    """The job's delivers list. A line stored before the list was kept, and one an earlier load left with its list
    unset, answers from its brief. None for a new lane."""
    stored = queue.document(DELIVERS_PREFIX + lane)
    if stored not in (None, LIST_UNSET):
        return tuple(json.loads(stored))
    return _delivers_in(stored, queue.document(lane))


def _delivers_in(listed: str | None, text: str | None) -> tuple[str, ...] | None:
    """``_stored_delivers`` of a list and a text already read."""
    if listed not in (None, LIST_UNSET):
        return tuple(json.loads(listed))
    brief = _brief_in(text)
    return delivers_of(brief) if brief else None


def _has_claimed(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    lane: str,
    env: Mapping[str, str],
    now: datetime,
) -> bool:
    """Whether the lane's CLAIM exists or is being written: a placed or started line, or a CLAIM the ledger shows."""
    return _row_claimed(config, queue, lane, queue.row(lane), env, now)


def _row_taken(row: Mapping[str, Any] | None) -> bool:
    """Whether the row itself says a send was made or the line is done."""
    return bool(row and (row.get("state") == STATE_DONE or row.get("started_at")))


def _taken_since(seen: Mapping[str, Any] | None, row: Mapping[str, Any] | None) -> bool:
    """Whether a send was made or the line was done after ``seen`` was read, a second send of a sent job included."""
    if row is None or not _row_taken(row):
        return False
    return (
        seen is None
        or not _row_taken(seen)
        or seen.get("started_at") != row.get("started_at")
    )


def _row_claimed(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    lane: str,
    row: Mapping[str, Any] | None,
    env: Mapping[str, str],
    now: datetime,
) -> bool:
    """``_has_claimed`` of a row already read."""
    if row is None:
        return False
    if _row_taken(row) or str(row.get("reason", "")).startswith(NEEDS_SPLIT):
        return True
    return lane in _recent_lanes(config, queue, env, now).claimed


def _holds_open_claim(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    lane: str,
    env: Mapping[str, str],
    now: datetime,
) -> bool:
    """Whether the ledger shows a CLAIM of ``lane`` with no TERMINAL after it.

    A verb run by hand carries no step environment: the contract's own read command is the fallback."""
    command_env = str(config["lane_rows"]["command_env"])
    declared = str((config.get("step_environment") or {}).get(command_env, ""))
    lanes = _recent_lanes(
        config, queue, {**env, command_env: env.get(command_env) or declared}, now
    )
    claimed_at = lanes.claim_at.get(lane)
    if claimed_at is None:
        return False
    ended_at = lanes.terminal_at.get(lane)
    return ended_at is None or ended_at < claimed_at


class _Stored(NamedTuple):
    """What the write of a load did with each line that passed the intake checks."""

    lines: dict[str, str]
    changed: list[ModelLineRefusal]
    not_loaded: list[ModelLineRefusal]


def _job_state(row: Mapping[str, Any] | None) -> str:
    """The word a refusal of a load names a job's state by."""
    state = str((row or {}).get("state") or "queued")
    return "started" if state != STATE_DONE and _row_taken(row) else state


def _store_lines(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    lines: Mapping[str, str],
    seen: Mapping[str, Mapping[str, Any] | None],
    hold: Mapping[str, str] | None,
) -> _Stored:
    """Store each job in one write over one read of it: whole, or not at all.

    Any claim, start, close, hold or other load between the read and the write changes a row the write is over, so
    the job is read and judged again. A line that changes a claimed job's delivers list is refused and that job's line
    ends ``needs-split``. A job that another holds, one claimed since the load first looked (``seen``) and, under a
    held load, one that cannot be held keep their text, list and start time and are answered ``NOT-LOADED`` with their
    state."""
    stored = _Stored({}, [], [])
    holder = f"{LOADER_PREFIX}{_stamp(now())}-{uuid.uuid4().hex}"
    loaded = _stamp(now())
    for lane, raw in lines.items():
        cells = raw.split("\t")
        ticket, wanted = cells[1], delivers_of(cells[5].replace("\\n", "\n"))
        left = f"{lane} kept changing while this load ran"
        fix = "load it again later"
        refusal = ""
        wrote = False
        for _ in queue.attempts():
            job = queue.read_job(lane, DELIVERS_PREFIX + lane, LOADED_AT_PREFIX + lane)
            if other := queue.load_holder(job.row):
                left = f"{lane} is held by {other} (state {_job_state(job.row)})"
                break
            state = (job.row or {}).get("state")
            # Work that is missing is stored as new, unless the job is closed or a lane has it.
            if job.text is None and (
                state in (STATE_DONE, STATE_REFUSED)
                or _row_taken(job.row)
                or (
                    state == STATE_LEASED
                    and _row_claimed(config, queue, lane, job.row, env, now())
                )
            ):
                left = f"{lane} is closed or claimed and has no stored work (state {_job_state(job.row)})"
                break
            have = _delivers_in(job.listed, job.text)
            if (
                have is not None
                and have != wanted
                and _row_claimed(config, queue, lane, job.row, env, now())
            ):
                reason = (
                    f"{NEEDS_SPLIT}: {lane} claimed with delivers={','.join(have) or UNHELD} and this load changes "
                    f"it to {','.join(wanted) or UNHELD}; the lane ends outcome={NEEDS_SPLIT}; fix: load the other "
                    "labels as a new line under a new name"
                )
                # A refused line is never sent again, so a lane that ends unfinished is not restarted on the old list.
                if queue.refuse_job(job, holder, reason, json.dumps(list(have))):
                    refusal = reason
                    break
            elif _taken_since(seen.get(lane), job.row):
                left = f"{lane} was claimed while this load ran (state {_job_state(job.row)})"
                break
            else:
                # A list left unset is read from the work beside it, which stays.
                keep = job.text is not None and job.listed == LIST_UNSET
                text = str(job.text) if keep else raw
                wanted = delivers_of(_brief_in(text))
                # A held load writes other work only over a job it can leave held.
                if (
                    hold is not None
                    and (job.text, have) != (text, wanted)
                    and not queue.takes_hold(job, hold)
                ):
                    left = (
                        f"{lane} cannot be held and keeps its stored work "
                        f"(state {_job_state(job.row)})"
                    )
                    fix = "to replace its work, load it without --held"
                    break
                listed = json.dumps(list(wanted))
                if queue.load_job(lane, job, text, listed, loaded, hold):
                    wrote = True
                    break
        if wrote:
            stored.lines[lane] = raw
        elif refusal:
            stored.changed.append(
                ModelLineRefusal(lane=lane, ticket=ticket, reason=refusal)
            )
            ended_appender(config, env, now)(lane, ticket, NEEDS_SPLIT)
        else:
            reason = f"NOT-LOADED: {left}; this load leaves it as it is; {fix}"
            stored.not_loaded.append(
                ModelLineRefusal(lane=lane, ticket=ticket, reason=reason)
            )
    return stored


def _with_repo_checks(
    lines: Mapping[str, str], read_config: ConfigReader
) -> dict[str, str]:
    """Each line with the target repository's commit checks appended to its brief cell (OMN-24650)."""
    out: dict[str, str] = {}
    for lane, raw in lines.items():
        cells = raw.split("\t")
        if block := repo_checks_block(
            cells[5].replace("\\n", "\n"), read_config, cells[1]
        ):
            cells[5] += "\\n" + block.replace("\t", " ").replace("\n", "\\n")
        out[lane] = "\t".join(cells)
    return out


def read_placement_limit(
    overlay_id: str,
    environ: Mapping[str, str],
    store: ProtocolOverlayStore | None = None,
) -> ModelPlacementCheckLimit:
    """The settings store's time limit of the placement check, with no default."""
    return load_store_setting(
        overlay_id, ModelPlacementCheckLimit, environ, store=store
    )


def _program_install(runner: str, module: str) -> Path:
    """The first folder above the queue's runner that holds the placement program's node."""
    node = Path("src", *module.split(".")[:3])
    for folder in Path(runner).parents:
        if (folder / node).is_dir():
            return folder
    raise PlacementCheckError(
        "placement check unavailable: no program above the runner; "
        "fix: name a runner of a current plugin install with queue-settings"
    )


def _changes_claimed_list(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: datetime,
    lane: str,
    raw: str,
) -> bool:
    """Whether the store's write will refuse this line for changing the delivers list of a claimed job."""
    held = _stored_delivers(queue, lane)
    return (
        held is not None
        and held != delivers_of(_brief_in(raw))
        and _has_claimed(config, queue, lane, env, now)
    )


def _placement_check(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    lines: Mapping[str, str],
    limits_store: ProtocolOverlayStore | None = None,
) -> tuple[dict[str, str], list[ModelLineRefusal], ModelPlacementLook]:
    """The lines to store, those the placement program refuses, and what the load says of its look (OMN-27841).

    Only a refusal drops a line. With no stored time limit nothing is asked, and no other limit stands in.
    """
    if not lines:
        return {}, [], ModelPlacementLook()
    route = config["placement_check"]
    try:
        limit = read_placement_limit(
            str(route["limit_overlay"]), env, store=limits_store
        )
    except NodeOverlayNotFoundError:
        return dict(lines), [], ModelPlacementLook(off="placement look off: no record")
    except Exception as exc:
        off = f"placement look off: {exc}"
        return dict(lines), [], ModelPlacementLook(off=off)
    # A line the write refuses anyway is not asked about, so its claimed job still ends needs-split.
    asked = {
        lane: raw
        for lane, raw in lines.items()
        if not _changes_claimed_list(config, queue, env, now(), lane, raw)
    }
    try:
        result = _ask_placement(config, queue, env, now, asked, limit)
    except Exception as exc:
        missing = str(exc) if isinstance(exc, PlacementCheckError) else ""
        missing = missing or f"the check failed ({type(exc).__name__}: {exc})"
        unread = (ModelPlacementUnknown(check="program", missing=missing),)
        result = ModelPlacementCheckResult(unknown=dict.fromkeys(asked, unread))
    refused = [
        ModelLineRefusal(lane=lane, ticket=lines[lane].split("\t")[1], reason=reason)
        for lane, reason in result.refused.items()
    ]
    kept = {lane: raw for lane, raw in lines.items() if lane not in result.refused}
    return kept, refused, HandlerPlacementCheck.look(len(asked), result)


def _ask_placement(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    lines: Mapping[str, str],
    limit: ModelPlacementCheckLimit,
) -> ModelPlacementCheckResult:
    """The placement program's answer for the brief each line's runner will be handed."""
    module = str(config["placement_check"]["module"])
    install = _program_install(placement_settings(queue).runner, module)
    clones = config["pr_state"]
    clone_root = Path(str(clones["clone_root"]))
    timeout = int(clones["git_timeout_seconds"])
    rsd = load_rsd_settings(env)
    checked: list[ModelPlacementCheckLine] = []
    # The brief the runner will be handed: the commit-check block, then the lines the launch adds.
    shown = _with_repo_checks(lines, base_config_reader(clone_root, timeout))
    for lane, raw in shown.items():
        cells = raw.split("\t")
        line = ModelLaneQueueLine(
            lane=lane,
            ticket=cells[1],
            repo=cells[2],
            host=cells[3],
            pr=cells[4],
            brief=cells[5].replace("\\n", "\n"),
        )
        checked.append(
            ModelPlacementCheckLine(
                lane=lane,
                ticket=line.ticket,
                repo=line.repo,
                pr=line.pr,
                brief=task_text(line, now(), rsd),
            )
        )
    check = create_handler_placement_check(
        argv=(
            str(config["runner_python"]),
            "-B",
            "-m",
            module,
            "--brief-site-check",
        ),
        child_env={**env, "PYTHONPATH": str(install / "src")},
        watcher_state=Path(
            env.get(WATCHER_STATE_ENV, "").strip() or str(clones["watcher_state"])
        ),
        clone_root=clone_root,
        git_timeout_seconds=timeout,
        time_limit_seconds=limit.time_limit_seconds,
        umbrella=lambda ticket: bool(
            _umbrella_refusals(ticket, "", env, queue.umbrella_tickets)
        ),
        now=now,
    )
    return check.handle(ModelPlacementCheckRequest(lines=tuple(checked)))


def ticket_scope(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: datetime,
    ticket: str,
) -> dict[str, Any]:
    """Each open label of ``ticket`` with the queue job that holds it, or ``NONE``.

    The open labels are those of the newest loaded line that quotes the ticket's criteria; with no such line the labels
    are unread, never an empty list. A placed job holds its labels until its lane writes a TERMINAL.
    """
    rows = queue.rows()
    jobs = sorted(
        (
            lane
            for lane in rows
            if (queue.document(lane) or "\t").split("\t")[1] == ticket
        ),
        key=lambda lane: queue.document(LOADED_AT_PREFIX + lane) or "",
    )
    labels = next(
        (
            found
            for lane in reversed(jobs)
            if (found := open_labels(ticket, _brief_of(queue, lane)))
        ),
        (),
    )
    if not labels:
        return {
            "ticket": ticket,
            "labels": None,
            "unread": f"no queue line quotes the open criteria of {ticket}",
        }
    lanes: ModelLaneRows | None = None
    holders: defaultdict[str, list[str]] = defaultdict(list)
    grace = ModelLaneQueueBounds.model_validate(config["bounds"]).claim_grace_seconds
    for lane in jobs:
        row = rows[lane]
        if row.get("state") == STATE_REFUSED or str(row.get("reason", "")).startswith(
            (MERGED_REASON_PREFIX, ALREADY_MET_REASON_PREFIX)
        ):
            continue
        if row.get("state") == STATE_DONE:
            lanes = lanes or _recent_lanes(config, queue, env, now)
            ended = lanes.terminal_at.get(lane)
            if lane in lanes.claimed:
                if ended is not None and ended >= lanes.claim_at[lane]:
                    continue
            elif ended is not None or not (
                (placed := row.get("placed_at"))
                and now - datetime.fromisoformat(str(placed)) < timedelta(seconds=grace)
            ):
                continue
        for label in _stored_delivers(queue, lane) or ():
            holders[label].append(lane)
    return {
        "ticket": ticket,
        "labels": {label: ",".join(holders[label]) or UNHELD for label in labels},
    }


def _ticket_reader(config: Mapping[str, Any], env: Mapping[str, str]) -> TicketReader:
    """The ticket read command of ``owed_criteria``, reading each ticket once."""
    owed = config["owed_criteria"]
    command_env = str(owed["command_env"])
    declared = config.get("step_environment") or {}
    return functools.cache(
        _TICKET_REFUSALS.ticket_reader(
            env.get(command_env, "") or str(declared.get(command_env, "")),
            timeout_seconds=int(owed["read_timeout_seconds"]),
        )
    )


def _refuse_patch_delivers(
    registry_root: Path, lines: Mapping[str, str]
) -> tuple[dict[str, str], list[ModelLineRefusal]]:
    """The lines to keep, and each line refused for a saved patch that delivers other labels than it proves."""
    kept = dict(lines)
    refused: list[ModelLineRefusal] = []
    for lane, raw in lines.items():
        cells = raw.split("\t")
        ticket, brief = cells[1], cells[5].replace("\\n", "\n")
        if reasons := saved_patch_refusals(ticket, brief, registry_root):
            del kept[lane]
            refused.append(
                ModelLineRefusal(lane=lane, ticket=ticket, reason="; ".join(reasons))
            )
    return kept, refused


def _load_settings(queue: HandlerFloorFillWorkQueue) -> dict[str, Any]:
    """What a load reads from the settings row; nothing when the store holds none, so a load still refuses."""
    try:
        settings = placement_settings(queue)
    except LaneQueueInputError:
        return {}
    return {
        "dev_read_prefix": settings.dev_runtime_read_prefix,
        "frozen_repos": settings.frozen_repos,
    }


class _CorrectedLoad(NamedTuple):
    """The load's text after ``correct_delivers``, and what it says of each continuing line."""

    text: str
    used: dict[str, list[str]]
    unread: list[dict[str, str]]
    unresolved: list[dict[str, str]]
    notes: dict[str, str]
    refused: list[ModelLineRefusal]


def _with_head_delivers(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    text: str,
    read: HeadDeliversReader,
    read_ticket: TicketReader,
) -> _CorrectedLoad:
    """Each continuing line's list corrected from its head, its own lines and its ticket (``correct_delivers``). A
    claimed job keeps what it claimed: its head moves under it."""
    out: list[str] = []
    load = _CorrectedLoad("", {}, [], [], {}, [])
    for raw in text.splitlines():
        cells = raw.split("\t")
        if raw.startswith("#") or len(cells) < 6:
            out.append(raw)
            continue
        lane, ticket, pr = cells[0], cells[1], cells[4]
        written = cells[5].replace("\\n", "\n")
        brief = without_head_delivers(written)
        if continues_change(pr, brief) and re.fullmatch(r"OMN-\d+", ticket):

            def criteria(ticket: str = ticket) -> list[str] | None:
                facts = read_ticket(ticket)
                return None if facts is None else facts.description.splitlines()

            found = read(pr, ticket)
            scope = correct_delivers(ticket, brief, found, criteria)
            claimed = None
            if (held := _stored_delivers(queue, lane)) is not None:
                exempt = head_delivers_of(_brief_of(queue, lane))
                # The ledger is read only when the answer would change what the job holds.
                if (
                    scope.refusals
                    or delivers_of(scope.brief) != held
                    or head_delivers_of(scope.brief) != exempt
                ) and _has_claimed(config, queue, lane, env, now()):
                    claimed = ClaimedScope(held, exempt)
                    scope = correct_delivers(ticket, brief, found, criteria, claimed)
            if scope.refusals:
                reason = "; ".join(scope.refusals)
                load.refused.append(
                    ModelLineRefusal(lane=lane, ticket=ticket, reason=reason)
                )
                continue
            brief = scope.brief
            if claimed is not None and not claimed.exempt:
                why = found.unread or (
                    "the job was claimed before any head was read and keeps that list"
                )
                load.unread.append({"lane": lane, "reason": why})
            elif found.unread:
                load.unread.append({"lane": lane, "reason": found.unread})
            else:
                load.used[lane] = list(delivers_of(brief))
            if scope.unresolved and not found.unread:
                load.unresolved.append({"lane": lane, "reason": scope.unresolved})
            if scope.notes:
                load.notes[lane] = "; ".join(scope.notes)
        if brief != written:
            cells[5] = brief.replace("\n", "\\n")
        out.append("\t".join(cells))
    return load._replace(text="".join(f"{line}\n" for line in out))


def load_text(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    text: str,
    *,
    held: bool = False,
    limits_store: ProtocolOverlayStore | None = None,
    hold_reason: str = "",
    held_until: datetime | None = None,
    read_ticket: TicketReader | None = None,
) -> tuple[dict[str, Any], tuple[ModelLineRefusal, ...]]:
    """The one load of queue lines, ``queue-load``'s: the intake checks, the store, the refusal rows."""
    try:  # Refused before any line is read, so a bad hold writes no refusal row and stores nothing.
        hold = queue.hold_row(held, hold_reason, held_until)
    except (HoldError, NotBeforeError) as exc:
        raise LaneQueueError(f"queue-load --held --reason --until: {exc}") from exc
    clones = config["pr_state"]
    at_base = (Path(str(clones["clone_root"])), int(clones["git_timeout_seconds"]))
    ticket_reader = read_ticket or _ticket_reader(config, env)
    # Each job's row before the load reads anything else: a claim that shows up later arrived while it ran.
    seen = {
        lane: queue.row(lane)
        for lane in (
            raw.split("\t")[0]
            for raw in text.splitlines()
            if "\t" in raw and not raw.startswith("#")
        )
    }
    corrected = _with_head_delivers(
        config,
        queue,
        env,
        now,
        text,
        head_delivers_reader(env, *at_base, str(clones["watcher_state"])),
        ticket_reader,
    )
    lines, refused = split_lines(
        corrected.text,
        controller_kept_out_reader(env),
        require_read_at=True,
        open_changes=watcher_open_changes_reader(env),
        **_load_settings(queue),
        base_file=base_file_reader(*at_base),
        public_repos=config["public_repos"],
        umbrella_tickets=queue.umbrella_tickets,
    )
    checked = _TICKET_REFUSALS.handle(
        ModelQueueTicketRefusalsRequest(
            lines=lines,
            read_ticket=ticket_reader,
            env=dict(env),
        )
    )
    lines = checked.lines
    lines, patched = _refuse_patch_delivers(at_base[0], lines)
    refused = (
        *corrected.refused,
        *refused,
        *(ModelLineRefusal(**each.model_dump()) for each in checked.refused),
        *patched,
    )
    lines, unplaceable, look = _placement_check(
        config, queue, env, now, lines, limits_store
    )
    refused = (*refused, *unplaceable)
    lines = _with_repo_checks(lines, base_config_reader(*at_base))
    done = _store_lines(config, queue, env, now, lines, seen, hold)
    lines = done.lines
    added = queue.enqueue(lines)
    stored = sum(queue.document(lane) is not None for lane in lines)
    append = refusal_appender(config, env, now)
    for each in refused:
        append(each.lane, each.ticket, each.reason)
    refused = (*refused, *done.changed, *done.not_loaded)
    answer: dict[str, Any] = {
        "read": len(lines),
        "added": added,
        "stored": stored,
        "stored_names": [lane for lane in lines if queue.document(lane) is not None],
        "refused_names": [each.lane for each in refused],
        "refused": [each.model_dump() for each in refused],
        "placement_look": look.model_dump(mode="json"),
    }
    if stored_from_head := {k: v for k, v in corrected.used.items() if k in lines}:
        answer["head_delivers"] = stored_from_head
    if corrected.unread:
        answer["head_delivers_unread"] = corrected.unread
    if corrected.unresolved:
        answer["scope_unresolved"] = corrected.unresolved
    if said := {k: v for k, v in corrected.notes.items() if k in lines}:
        answer["delivers_corrected"] = said
    if checked.labels_unread:
        answer["doubled_labels_unread"] = list(checked.labels_unread)
    if checked.assignees_unread:
        answer["assignees_unread"] = list(checked.assignees_unread)
    if done.not_loaded:
        answer["not_loaded"] = [each.lane for each in done.not_loaded]
    return answer, tuple(refused)


def _held_labels(queue: HandlerFloorFillWorkQueue, ticket: str) -> frozenset[str]:
    """The labels of ``ticket`` that a queue line not yet done or refused delivers."""
    held: set[str] = set()
    for lane, row in queue.rows().items():
        if row.get("state") in (STATE_DONE, STATE_REFUSED):
            continue
        cells = (queue.document(lane) or "\t").split("\t")
        if cells[1] == ticket:
            held.update(_stored_delivers(queue, lane) or ())
    return frozenset(held)


def queue_owed_criteria(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    *,
    limits_store: ProtocolOverlayStore | None = None,
) -> dict[str, Any]:
    """Load one follow-up line for each merged change that left a criterion of its ticket out, once (OMN-26961)."""
    owed = config["owed_criteria"]
    state = config["pr_state"]
    clone_root = Path(str(state["clone_root"]))
    merged = merged_deliveries(
        clone_root,
        contract_clones(clone_root, [str(repo) for repo in owed["skip_repos"]]),
        [str(ref) for ref in state["clone_refs"]],
        lookback_seconds=int(owed["lookback_seconds"]),
        timeout_seconds=int(state["git_timeout_seconds"]),
    )
    reader = _ticket_reader(config, env)
    request = ModelOwedCriteriaRequest(
        merged=merged,
        settled=frozenset(
            change.key
            for change in merged
            if queue.document(OWED_PREFIX + change.key) is not None
        ),
        read_at=now(),
        max_ticket_reads=int(owed["max_ticket_reads"]),
        budget_seconds=float(owed["budget_seconds"]),
        line_host=str(owed["line_host"]),
    )
    result = owed_criteria_lines(
        request,
        reader,
        held=lambda ticket: _held_labels(queue, ticket),
        open_changes=watcher_open_changes_reader(env),
    )
    answer: dict[str, Any] = {"stored_names": [], "refused_names": []}
    if result.lines:
        answer, refused = load_text(
            config,
            queue,
            env,
            now,
            "".join(f"{each.raw}\n" for each in result.lines),
            limits_store=limits_store,
            read_ticket=reader,
        )
        for each_refused in refused:
            sys.stderr.write(f"lane-queue OWED-REFUSED {each_refused.reason}\n")
    # A refused line has its own ledger row; it is settled too, so a merge is answered once.
    # A line that was not loaded stays owed: the next pass loads it.
    for line in result.lines:
        if line.lane in answer.get("not_loaded", ()):
            continue
        queue.put_document(
            OWED_PREFIX + line.change, f"{line.lane} {','.join(line.missing)}"
        )
    for change in result.nothing_owed:
        queue.put_document(OWED_PREFIX + change, UNHELD)
    for ticket in result.unread:
        sys.stderr.write(f"lane-queue OWED-UNREAD {ticket}\n")
    return {**answer, "unread": list(result.unread)}


def queue_owed_readings(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    *,
    read_list: Callable[[], Sequence[bytes]] | None = None,
    limits_store: ProtocolOverlayStore | None = None,
) -> dict[str, Any]:
    """Load one read-only line for each requirement the newest closer run is missing a lab reading of (OMN-28330).

    The stored limit is read first: with no limit or no age the topic is not read and no line is loaded.
    """
    declared = config["owed_readings"]
    answer: dict[str, Any] = {"stored_names": [], "refused_names": [], "unread": []}
    try:
        settings = load_store_setting(
            str(config["owed_readings"]["limits_overlay"]),
            ModelOwedReadingsSettings,
            env,
            store=limits_store,
        )
    except Exception as exc:
        answer["unread"] = [f"limit not read: {type(exc).__name__}: {exc}"]
        return answer
    if settings.max_lines_per_pass is None or settings.max_list_age_seconds is None:
        answer["unread"] = [
            f"limit not read: {declared['limits_overlay']} holds no max_lines_per_pass or max_list_age_seconds"
        ]
        return answer

    def live_list() -> Sequence[bytes]:
        return read_integration_publications(
            topic=str(declared["topic"]),
            bus_lane=str(declared["bus_lane"]),
            kafka_bootstrap=None,
            root=workspace_root(env),
            window_s=float(declared["window_seconds"]),
        )

    try:
        publications = tuple((read_list or live_list)())
    except Exception as exc:
        answer["unread"] = [f"list unreadable: {type(exc).__name__}: {exc}"]
        return answer
    result = owed_reading_lines(
        ModelOwedReadingsRequest(
            publications=publications,
            read_at=now(),
            max_lines=settings.max_lines_per_pass,
            max_list_age_seconds=settings.max_list_age_seconds,
            line_host=str(declared["line_host"]),
            record_command=str(declared["record_command"]),
        ),
        settled=lambda key: queue.document(OWED_READING_PREFIX + key) is not None,
    )
    if result.lines:
        loaded, refused = load_text(
            config,
            queue,
            env,
            now,
            "".join(f"{each.raw}\n" for each in result.lines),
            limits_store=limits_store,
        )
        answer.update(loaded)
        for each_refused in refused:
            sys.stderr.write(f"lane-queue OWED-READING-REFUSED {each_refused.reason}\n")
    # A refused line has its own ledger row; it is settled too, so a requirement is answered once.
    # A line that was not loaded stays owed: the next pass loads it.
    for line in result.lines:
        if line.lane not in answer.get("not_loaded", ()):
            queue.put_document(OWED_READING_PREFIX + line.key, line.lane)
    answer["unread"] = list(result.unread)
    return answer


def read_second_reader_limits(
    overlay_id: str,
    environ: Mapping[str, str],
    store: ProtocolOverlayStore | None = None,
) -> ModelSecondReaderLimits:
    """The settings store's limits of the second-reader read, with no default."""
    return load_store_setting(overlay_id, ModelSecondReaderLimits, environ, store=store)


def queue_second_reader_lines(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    lanes: ModelLaneRows,
    lanes_window: tuple[datetime, datetime],
    *,
    limits_store: ProtocolOverlayStore | None = None,
) -> ModelSecondReaderOutcome:
    """Load one line for each draft whose lane asked for a second reader, once per head (OMN-27838)."""
    declared = config["second_reader_lines"]
    state = config["pr_state"]
    clone_root = Path(str(state["clone_root"]))
    timeout = int(state["git_timeout_seconds"])
    rows_config = config["lane_rows"]
    argv = [
        *shlex.split(env.get(str(rows_config["command_env"]), "")),
        *map(str, rows_config["command_args"]),
    ]
    lanes_since, until = lanes_window
    phrase = str(declared["phrase"])
    watcher = env.get(WATCHER_STATE_ENV, "").strip() or str(state["watcher_state"])
    prs = json.loads(Path(watcher).read_text(encoding="utf-8"))["prs"]
    drafts = {
        pr: ModelSecondReaderDraft.model_validate(record.get("facts") or {})
        for pr, record in prs.items()
    }
    # No open draft, no one can be waiting: the ledger is not read.
    if not any(d.draft and d.state.upper() == "OPEN" for d in drafts.values()):
        return ModelSecondReaderOutcome(
            passed_over=("no open draft: the ledger was not read",)
        )
    limits = read_second_reader_limits(
        str(declared["limits_overlay"]), env, store=limits_store
    )
    since = until - timedelta(seconds=limits.lookback_seconds)
    asking = _status_rows(
        rows_config, argv, since, until, ("MSG", "TERMINAL"), str(declared["term"])
    )

    @functools.cache
    def claims() -> tuple[tuple[str, str, datetime], ...]:
        return tuple(
            (str(row["row_lane"]), cells.get("pr", ""), _row_time(row))
            for row in _status_rows(
                rows_config, argv, lanes_since, until, ("CLAIM",), "pr="
            )
            for cells in [_cells(row)]
        )

    def queued(pr: str) -> str:
        for lane, row in queue.rows().items():
            if row.get("state") in (STATE_DONE, STATE_REFUSED):
                continue
            cells = (queue.document(lane) or "").split("\t")
            if len(cells) > 4 and cells[4] == pr:
                return lane
        return ""

    def held(pr: str, asker: str) -> str:
        if any(claim.lane == asker for claim in lanes.open_claims):
            return asker
        for lane, named, at in claims():
            ended = lanes.terminal_at.get(lane)
            if named.rpartition("/")[2] == pr and (ended is None or ended < at):
                return lane
        return queued(pr)

    read = ModelSecondReaderRequest(
        rows=tuple(ModelSecondReaderRow.model_validate(row) for row in asking),
        drafts=drafts,
        read_at=now(),
        max_lines=limits.max_lines_per_pass,
        phrase=phrase,
        line_host=str(declared["line_host"]),
    )
    left: set[str] = set()

    def load(text: str) -> tuple[ModelLineRefusal, ...]:
        answer, refused = load_text(
            config, queue, env, now, text, limits_store=limits_store
        )
        left.update(answer.get("not_loaded", ()))
        return refused

    return second_reader_outcome(
        ModelSecondReaderOutcomeRequest(
            read=read,
            read_delivers=head_delivers_reader(env, clone_root, timeout, watcher),
            accepted=head_accepted(clone_root, timeout),
            held=held,
            settled=lambda key: queue.document(SECOND_READER_PREFIX + key) is not None,
            load=load,
            left_out=left.__contains__,
            settle=lambda key, lane: queue.put_document(
                SECOND_READER_PREFIX + key, lane
            ),
        )
    )


def add_arguments(parser: argparse.ArgumentParser, verb: str) -> None:
    parser.add_argument("--registry-root", required=True)
    if verb in ("queue-load", "queue-settings"):
        parser.add_argument("--file", required=True)
    if verb == "queue-load":
        parser.add_argument("--held", action="store_true")
        parser.add_argument("--reason", default="")
        parser.add_argument("--until")
    if verb == "queue-activate":
        parser.add_argument("--lane", action="append", default=[])
    if verb == "queue-scope":
        parser.add_argument("--ticket", required=True)
    if verb == "queue-read":
        parser.add_argument("--reasons", action="store_true")
    if verb == "queue-retire-gone-prs":
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--state-file")
    if verb == "queue-retire":
        parser.add_argument("--lane", required=True)
        parser.add_argument("--reason", required=True)
        parser.add_argument("--dry-run", action="store_true")


def _file_text(path: str) -> str:
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


def _until(text: str | None) -> datetime | None:
    if text is None:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise LaneQueueError(f"--until is not an ISO 8601 time: {text}") from exc


def _place(
    args: argparse.Namespace,
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    plan: ModelLaneQueuePlan,
    batch: LedgerRowBatch,
    limits_store: ProtocolOverlayStore | None,
) -> str:
    """The launch step: place the plan's lines and keep the rows of the ones it closes in ``batch``."""
    bounds = ModelLaneQueueBounds.model_validate(
        with_store_limits(config, env, limits_store)["bounds"]
    )
    settings = placement_settings(queue)
    secrets = store_secrets(config, settings) if plan.take else {}
    look = start_look(config, env, plan.placer) if plan.take else None
    place = runner_placer(config, settings, {**env, **secrets}, look)
    start_by = start_until(
        plan.placer,
        now=now(),
        execution_seconds=int(
            schedule_execution_timeout(
                timedelta(seconds=int(config["interval_seconds"]))
            ).total_seconds()
        ),
        activity_seconds=int(config["activity_timeout_seconds"]),
        place_seconds=int(config["place_timeout_seconds"]),
    )
    launched = launch_tick(
        plan,
        queue,
        place,
        bounds,
        start_by=start_by,
        now=now,
        on_refused=batch.refused(),
        already_met=already_met_reader(config, env, now, args.registry_root)
        if plan.take
        else None,
        empty_endings=empty_endings_reader(config, env, now, queue)
        if plan.take
        else None,
        resend=resend_reader(config, env, now) if plan.take else None,
        attempt_noted=None if look is None else look.attempt,
    )
    for each in launched.placements:
        if each.outcome == RESEND_REFUSED:
            sys.stderr.write(f"lane-queue {each.lane}: {each.reason}\n")
    if launched.shortfall:
        sys.stderr.write(f"lane-queue SHORTFALL {launched.shortfall}\n")
    for left in launched.p0_unplaced:
        sys.stderr.write(f"lane-queue P0-UNPLACED {left.lane}: {left.reason}\n")
    return launched.model_dump_json()


def _answer(
    args: argparse.Namespace,
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    limits_store: ProtocolOverlayStore | None = None,
) -> str:
    bounds = ModelLaneQueueBounds.model_validate(config["bounds"])
    if args.verb == "queue-plan":
        placer = env.get(ENV_STEP_KEY, "").rpartition("/")[0]
        if not placer:
            raise LaneQueueInputError(f"placer: {ENV_STEP_KEY} names no run")
        settings = placement_settings(queue)
        # Read before a line is leased: a pass that cannot read the limit leases nothing.
        bounds = ModelLaneQueueBounds.model_validate(
            with_store_limits(config, env, limits_store)["bounds"]
        )
        batch = LedgerRowBatch(config, env, now)
        # Read once, before a line is leased; every line of this pass is judged on it (OMN-28116).
        queue.umbrella_tickets = pass_umbrella_tickets()
        # Before the lease, so this pass can take the line. A read that fails never stops the plan.
        try:
            queue_owed_criteria(config, queue, env, now, limits_store=limits_store)
        except (
            LaneQueueError,
            NodeOverlayError,
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:
            sys.stderr.write(f"lane-queue OWED-FAILED {type(exc).__name__}: {exc}\n")
        try:
            readings_unread = tuple(
                queue_owed_readings(config, queue, env, now, limits_store=limits_store)[
                    "unread"
                ]
            )
        except (
            LaneQueueError,
            NodeOverlayError,
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:
            readings_unread = (f"pass failed: {type(exc).__name__}: {exc}",)
        for why in readings_unread:
            sys.stderr.write(f"lane-queue OWED-READING-UNREAD {why}\n")
        # A minute ahead, so a row stamped by a host whose clock runs fast is inside the last window.
        until = now() + timedelta(minutes=1)
        since = until - timedelta(seconds=bounds.claim_lookback_seconds)
        lanes = lane_rows(config["lane_rows"], since, until, env, cache=queue)
        # Before the lease, so this pass can take the line. A read that fails never stops the plan.
        try:
            second = queue_second_reader_lines(
                config,
                queue,
                env,
                now,
                lanes,
                (since, until),
                limits_store=limits_store,
            )
        except (
            LaneQueueError,
            LaneQueueInputError,
            NodeOverlayError,
            OSError,
            RuntimeError,
            ValueError,
            LookupError,
        ) as exc:
            why = f"pass failed: {type(exc).__name__}: {exc}"
            second = ModelSecondReaderOutcome(unread=(why,))
        for why in second.unread:
            sys.stderr.write(f"lane-queue SECOND-READER-UNREAD {why}\n")
        plan = plan_lines(
            queue,
            placer=placer,
            room=max(0, settings.max_running_lanes - len(lanes.running)),
            claimed=lanes.claimed,
            crashed=lanes.crashed_after_claim(now(), bounds.claim_lookback_seconds),
            why=lanes.why,
            notes=lanes.notes,
            on_queue_ended=batch.ended(),
            now=now(),
            bounds=bounds,
            gone_pr=reader_from_config(config["pr_state"]),
            draft_pr=drafts_from_config(config["pr_state"]),
            on_refused=batch.refused(),
            busy_tickets=running_tickets(lanes),
            busy_prs=running_prs(lanes),
            holders=running_holders(lanes),
            no_host=lanes.no_host,
            host_state=lanes.host_state,
            runner_refused=lanes.runner_refused,
        )
        # The launch step appends the plan's rows after its placements, so none of them holds back a start.
        return plan.model_copy(
            update={
                "status_rows": batch.drain(),
                "owed_readings_unread": readings_unread,
                "umbrella_tickets": queue.umbrella_tickets,
                "second_readers": second,
            }
        ).model_dump_json()
    if args.verb == "queue-place":
        plan = ModelLaneQueuePlan.model_validate_json(sys.stdin.read())
        queue.umbrella_tickets = plan.umbrella_tickets
        batch = LedgerRowBatch(config, env, now)
        batch.extend(plan.status_rows)
        try:
            return _place(args, config, queue, env, now, plan, batch, limits_store)
        finally:
            batch.flush()
    if args.verb == "queue-load":
        loaded_answer, refused = load_text(
            config,
            queue,
            env,
            now,
            _file_text(args.file),
            held=args.held,
            limits_store=limits_store,
            hold_reason=args.reason,
            held_until=_until(args.until),
        )
        if refused:
            raise LoadRefusedError(json.dumps(loaded_answer), refused)
        return json.dumps(loaded_answer)
    if args.verb == "queue-scope":
        return json.dumps(ticket_scope(config, queue, env, now(), args.ticket))
    if args.verb == "queue-activate":
        return json.dumps({"activated": queue.activate(args.lane or None)})
    if args.verb == "queue-settings":
        wanted = ModelLaneQueueSettings.model_validate_json(_file_text(args.file))
        queue.put_document(SETTINGS_KEY, wanted.model_dump_json())
        return json.dumps({"stored": placement_settings(queue) == wanted})
    if args.verb == "queue-retire-gone-prs":
        reader = reader_from_config(
            config["pr_state"],
            watcher_state=Path(args.state_file) if args.state_file else None,
        )
        sweeper = f"queue-retire-gone-prs-{now():%Y%m%dT%H%M%SZ}"
        merged: list[str] = []
        closed: list[str] = []
        for lane in queue.pending():
            gone = retire_gone_pr(queue, lane, sweeper, reader, dry_run=args.dry_run)
            if gone is not None:
                (merged if gone.state == MERGED else closed).append(lane)
        return json.dumps(
            {
                "merged": merged,
                "closed": closed,
                "kept": len(queue.pending())
                - (len(merged) + len(closed)) * bool(args.dry_run),
                "dry_run": bool(args.dry_run),
            }
        )
    if args.verb == "queue-retire":
        if not args.reason.strip():
            raise LaneQueueError(
                f"{args.lane}: --reason is blank; name what replaced it"
            )
        reason = f"retired: {args.reason.strip()}"
        was = retire_line(
            queue,
            args.lane,
            f"queue-retire-{_stamp(now())}",
            reason,
            holds_claim=lambda lane: _holds_open_claim(config, queue, lane, env, now()),
            dry_run=args.dry_run,
        )
        return json.dumps(
            {
                "retired": args.lane,
                "was": was,
                "reason": reason,
                "dry_run": bool(args.dry_run),
            }
        )
    answer: dict[str, object] = {"counts": queue.counts()}
    if args.reasons:
        answer["reasons"] = {
            lane: f"{row.get('state')}: {row['reason']}"
            + (f" (until {row['held_until']})" if "held_until" in row else "")
            for lane, row in queue.rows().items()
            if row.get("reason")
        }
    return json.dumps(answer)


def run_verb(
    args: argparse.Namespace,
    *,
    store: ProtocolFloorStateStore | None = None,
    environ: Mapping[str, str] | None = None,
    limits_store: ProtocolOverlayStore | None = None,
) -> int:
    config = load_queue_config(args.registry_root)

    def now() -> datetime:
        return datetime.now(UTC)

    env = process_environment() if environ is None else environ
    if store is None:
        from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue import (
            live_store,
        )

        store = live_store(env)
    admitted = admit_step(
        ModelQueueStepAdmissionRequest(
            verb=args.verb, env=env, config=config, store=store
        )
    )
    queue = HandlerFloorFillWorkQueue(
        store=admitted.store,
        now=now,
        lease_ttl_seconds=int(config["lease_ttl_seconds"]),
    )
    try:
        if admitted.refused:
            raise LaneQueueError(admitted.refused)
        answer = _answer(args, config, queue, env, now, limits_store)
    except LoadRefusedError as exc:
        sys.stdout.write(exc.answer + "\n")
        for each in exc.refused:
            sys.stderr.write(f"lane-queue REFUSED {each.reason}\n")
        return EXIT_LINE_REFUSED
    except (LaneQueueInputError, NodeOverlayError) as exc:
        sys.stderr.write(f"lane-queue REFUSED {exc}\n")
        return EXIT_INPUT_UNAVAILABLE
    except LaneQueueError as exc:
        sys.stderr.write(f"lane-queue REFUSED {exc}\n")
        return EXIT_LINE_REFUSED
    sys.stdout.write(answer + "\n")
    return 0
