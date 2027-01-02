# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane queue fill's two steps over the shared work queue (OMN-26962).

A line is one lane to place, tab separated: lane, ticket, repo, host, pr (``-`` for none), brief (a literal ``\\n`` is a
line break) and model (empty for sonnet). The lines live in the fill's shared store, one lease per line, so any lab host
reads the same queue and no file on one machine holds it.

The plan step reopens a placed line whose lane never wrote its CLAIM, closes a line whose lane already claimed (another
fill sent it), retires a line whose pull request is merged (done) or closed (refused with its reason), and leases at most
``room`` lines (the ceiling on running lanes less those running, never a fixed count), one per ticket. A line whose brief
has ``second-lane-pr=<repo>#<n>`` on a line of its own accepts a change another lane wrote: it is leased by that pull
request instead, so it waits only while another second lane of it is live, leased or on its way (OMN-24049). A line that
writes to a pull request waits while any lane holds that request, under any ticket (OMN-28580).
The launch step marks each line started, places it and settles it, and keeps starting lines until the run's own deadline: a
slot freed by a refused line takes the next leased line, and a line the deadline reaches first goes back uncounted. Either step may run again after its worker died: a repeated plan resumes the leases its run holds, and a line
that was started but not settled is never started again until the ledger shows, after ``settle_seconds``, that no lane
of its name claimed.
A placement does not wait for its host to report (OMN-27840): a later plan reads the report, and a placed line with
none after ``claim_grace_seconds`` is reopened as never started.

A line whose brief has ``priority: P0`` on a line of its own is leased and started before every line without it, and
both answers name each such line the pass left unplaced, with why.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from threading import Condition, Event, Lock
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.handlers.pr_repair_facts import LANE_PREFIX
from omnimarket.handlers.rsd_version import (
    VERSION_LINE_PREFIX,
    decide_rsd_version,
    load_rsd_settings,
)
from omnimarket.models.rsd_version.model_rsd_version import (
    ModelRsdSettings,
    ModelRsdVersionRequest,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    END_MARK,
    STATE_DONE,
    STATE_LEASED,
    STATE_QUEUED,
    STATE_REFUSED,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    MERGED,
    MERGED_REASON_PREFIX,
    DraftPrReader,
    GonePrReader,
    ModelGonePr,
    first_gone,
    named_prs,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    NO_HOST,
    RESEND_REFUSED,
    ModelPlacementVerdict,
    ModelResendRuling,
    judge,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    READ_AT_FIX,
    BaseFileReader,
    KeptOut,
    ModelFrozenRepo,
    OpenChanges,
    delivers_line,
    intake_problems,
    is_read_only,
    public_lab_refusals,
    read_at,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlacesRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderOutcome,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_places import (
    ProtocolQueuePlaces,
)


class StoppedBy(StrEnum):
    """Why a launch run stopped placing lines."""

    DONE = "done"
    DEADLINE = "deadline"
    NO_SLOT = "host"


COLUMNS = ("lane", "ticket", "repo", "host", "pr", "brief", "model")
DEFAULT_MODEL = "sonnet"
NO_PR = "-"
RUN_STOPPED = (
    "not tried: earlier lines of the run in a row found no host or a host fault"
)
RUN_OUT_OF_TIME = "not tried: the run had too little time left to place another line"
RUN_FULL = "not tried: the run placed as many lines as it had room for"
STOPPED_BY_DONE = StoppedBy.DONE
STOPPED_BY_DEADLINE = StoppedBy.DEADLINE
STOPPED_BY_HOST = StoppedBy.NO_SLOT
#: The scheduled start a schedule puts at the end of its run's workflow id, ``<schedule>-<UTC stamp>``.
_RUN_START = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})Z$")
_PR_NAMED = re.compile(r"(?<![\w./-])([A-Za-z][\w.-]*#\d+)\b")
_PR_DECLARED = re.compile(r"(?:cites|continues|supersedes)-pr=([\w.-]+#\d+)")


class LaneQueueError(ValueError):
    """A queue line that is not a lane: the wrong column count or an empty required cell."""


class ModelLaneQueueLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(pattern=r"^[A-Za-z0-9][\w.-]*$")
    ticket: str = Field(pattern=r"^[A-Z]+-\d+$")
    repo: str = Field(min_length=1)
    host: str = Field(min_length=1)
    pr: str = Field(min_length=1)
    brief: str = Field(min_length=1)
    model: str = DEFAULT_MODEL

    @property
    def raw(self) -> str:
        return "\t".join(
            (
                self.lane,
                self.ticket,
                self.repo,
                self.host,
                self.pr,
                self.brief.replace("\n", "\\n"),
                self.model,
            )
        )


class ModelLaneQueueUnplaced(BaseModel):
    """A P0 line the pass left unplaced, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    reason: str


class ModelLaneQueuePlan(BaseModel):
    """The plan step's answer: the lanes this run leased, and what it read on the way."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    placer: str
    take: tuple[str, ...] = ()
    #: Parallel starts by rank. Plans written before grouping carry only take.
    start_groups: tuple[tuple[str, ...], ...] = ()
    #: The ceiling on running lanes less those running: what this run may place. Never capped by a per-run count.
    room: int = Field(ge=0)
    #: How many lines this run holds a lease on (``len(take)``), so a reader sees leased against room and pending.
    leased: int = Field(ge=0)
    pending: int = Field(ge=0)
    already_claimed: tuple[str, ...] = ()
    never_started: tuple[str, ...] = ()
    gave_up: tuple[str, ...] = ()
    unsettled: tuple[str, ...] = ()
    malformed: tuple[str, ...] = ()
    #: Repair lines left queued because their change is a draft that waits for a ready place (OMN-27100).
    held_draft: tuple[str, ...] = ()
    #: Lines closed as done because the pull request they continue merged, and refused because it closed.
    pr_merged: tuple[str, ...] = ()
    pr_closed: tuple[str, ...] = ()
    #: The leased lines marked P0, and the P0 lines this plan did not lease.
    p0_taken: tuple[str, ...] = ()
    p0_unplaced: tuple[ModelLaneQueueUnplaced, ...] = ()
    #: The STATUS rows of the lines this plan closed, which the launch step appends after its placements.
    status_rows: tuple[str, ...] = ()
    #: The umbrella ticket set the plan step read, which the launch step of the same pass uses (OMN-28116).
    umbrella_tickets: tuple[str, ...] | None = None
    #: Why this pass loaded no line from the closer's list of owed lab readings, or from one entry of it (OMN-28330).
    owed_readings_unread: tuple[str, ...] = ()
    #: Each waiting line a pull request held back: the request and the lane that holds it.
    pr_held: Mapping[str, str] = Field(default_factory=dict)
    #: What this pass did with the changes that asked for a second reader; None when no plan pass read them.
    second_readers: ModelSecondReaderOutcome | None = None


class ModelLaneQueuePlacement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    outcome: str
    reason: str = ""
    exit_code: int | None = None


class ModelLaneQueueLaunch(BaseModel):
    """The launch step's answer: one named outcome per leased line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    placed: int = Field(ge=0)
    #: The plan's room, leased and pending, carried so the run's answer reads on its own.
    room: int = Field(ge=0)
    leased: int = Field(ge=0)
    pending: int = Field(ge=0)
    #: Lines a placement was started for (a line the run stopped before is not attempted).
    attempted: int = Field(ge=0)
    #: ``done`` (every leased line was tried), ``deadline`` (too little time left to start another) or ``host``.
    stopped_by: str
    #: Empty, or the named shortfall when placed is far below what room and pending allowed.
    shortfall: str = ""
    placements: tuple[ModelLaneQueuePlacement, ...] = ()
    #: Every P0 line that waited on this run and was not placed, with its refusal.
    p0_unplaced: tuple[ModelLaneQueueUnplaced, ...] = ()


class ModelLaneQueueBounds(BaseModel):
    """The contract's bounds of the two steps."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Placements run side by side. The contract holds no value: a step that places reads it from the settings store
    #: (``ModelLaneQueueLimits``), and a launch with none refuses.
    max_parallel: int | None = Field(default=None, ge=1)
    max_attempts: int = Field(ge=1)
    #: This many no-host or host-fault answers in a row, with no line placed between them, stop the run.
    max_stop_answers_in_a_row: int = Field(ge=1)
    #: A line's host cell that pins no host: the runner places it on any host with a free slot.
    pool_host: str = Field(min_length=1)
    #: A run that placed under this share of ``min(room, pending)`` is flagged in its answer.
    shortfall_percent: int = Field(ge=1, le=100)
    #: A started line with no CLAIM is left alone this long: its runner may still be placing the lane.
    settle_seconds: int = Field(ge=1)
    #: A placed line with no CLAIM after this long never started; older than ``claim_lookback_seconds`` it is not judged.
    claim_grace_seconds: int = Field(ge=1)
    claim_lookback_seconds: int = Field(ge=1)
    max_restarts: int = Field(ge=0)
    #: Starts the lab's own hosts refused (exit 75) in a row before the line is sent once a ``host_state_delay_seconds``, not once a pass.
    max_host_state_ends: int = Field(default=6, ge=1)
    host_state_delay_seconds: int = Field(default=1800, ge=1)
    #: Ordinary lines allowed alongside P0 on independent pinned hosts. From the store.
    ordinary_places: int | None = Field(default=None, ge=0)


class ModelLaneQueueSettings(BaseModel):
    """The operator's placement settings, a row of the queue's own store.

    The ceiling on running lanes, the runner and its flags and the brief check's secret names.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_running_lanes: int = Field(ge=0)
    #: The remote-lane runner the host's live lanes run; the installed plugin cache also holds rolled back copies of it.
    runner: str = Field(pattern=r"^/")
    place_flags: tuple[str, ...] = Field(min_length=1)
    secret_folder: str = Field(pattern=r"^/[\w./-]+$")
    secret_names: tuple[str, ...]
    #: The deployment's command prefix that reads the dev cluster (reader and namespace), named by DEV-RUNTIME-DOCKER.
    dev_runtime_read_prefix: str = ""
    #: Repositories that take no new work, by name. Empty refuses nothing; the names are the deployment's, never here.
    frozen_repos: dict[str, ModelFrozenRepo] = Field(default_factory=dict)

    @field_validator("place_flags")
    @classmethod
    def _one_ledger(cls, flags: tuple[str, ...]) -> tuple[str, ...]:
        """``place`` hands its own ledger to the runner it starts. A second one for the runner makes the append tool take
        it for a scratch copy, and the lane's CLAIM goes to a file on this host instead of the bus."""
        if any(flag.startswith("--start-arg=--ledger") for flag in flags):
            raise ValueError("the runner takes its ledger from place, never a second")
        return flags


#: Places one line and answers the runner's exit code and output; None when the run was cut off with no answer.
Placer = Callable[[ModelLaneQueueLine], tuple[int, str] | None]


#: The reason prefix of a line that ended done because its criteria already pass: it is never reopened and holds no label.
ALREADY_MET_REASON_PREFIX = "already-met"
ALREADY_MET = "already-met"
#: Reads a line before its job is sent: why the line is already met, or None to place it. Given the last moment a
#: placement may start, so a reading that could run past it is not begun, and the step's hold on the line's lease: the
#: reader calls it after a reading that finds the line met and before it writes the line's row, and writes none when it
#: answers False. A met answer means that row was written, so the line is closed only with its receipt (OMN-28209).
AlreadyMet = Callable[[ModelLaneQueueLine, datetime, Callable[[], bool]], str | None]
#: Asked before the already-met reading: why the line is refused after empty endings in a row, or None to go on. Given
#: the last moment a placement may start, so no read is begun past it (OMN-28209).
EmptyEndings = Callable[[ModelLaneQueueLine, datetime], str | None]
#: The outcome of a line refused for them.
REFUSED_EMPTY = "empty-endings"
#: Asked first about each line about to be sent: why it is refused or held, or None to go on (OMN-28304).
ResendGuard = Callable[[ModelLaneQueueLine, datetime], ModelResendRuling | None]

#: Told once for each line that ends refused: its lane, its ticket and the refusal's text.
RefusedHook = Callable[[str, str, str], None]
REASON_CHARS = 300
NO_TICKET = "-"


def ended_status_row(lane: str, ticket: str, outcome: str, at: datetime) -> str:
    """The ledger STATUS row of a line whose lane ended unfinished a second time: the queue sends it no more."""
    stamp = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"{stamp} | STATUS | lane={lane} | state=queue-ended | ticket={ticket or NO_TICKET}"
        f" | outcome={outcome}"
    )


def refusal_status_row(lane: str, ticket: str, reason: str, at: datetime) -> str:
    """The ledger STATUS row of a line that ended refused: a refusal otherwise lives only in the queue's own row."""
    said = " ".join(reason.replace(" | ", " ").split())[:REASON_CHARS]
    stamp = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"{stamp} | STATUS | lane={lane} | state=queue-refused | ticket={ticket or NO_TICKET}"
        f" | reason={said}"
    )


def parse_line(
    text: str,
    kept_out: KeptOut | None = None,
    open_changes: OpenChanges | None = None,
    dev_read_prefix: str = "",
    frozen_repos: Mapping[str, ModelFrozenRepo] | None = None,
    base_file: BaseFileReader | None = None,
    public_repos: Collection[str] = (),
    umbrella_tickets: Collection[str] | None = None,
) -> ModelLaneQueueLine:
    cells = text.rstrip("\n").split("\t")
    if len(cells) not in (len(COLUMNS) - 1, len(COLUMNS)):
        raise LaneQueueError(
            f"a queue line has {len(cells)} columns, not {len(COLUMNS)}: {text[:80]!r}"
        )
    values = dict(zip(COLUMNS, cells, strict=False))
    values["model"] = values.get("model") or DEFAULT_MODEL
    values["brief"] = values["brief"].replace("\\n", "\n")
    try:
        line = ModelLaneQueueLine(**values)
    except ValueError as exc:
        raise LaneQueueError(f"a queue line has a bad cell: {text[:80]!r}") from exc
    if problems := intake_problems(
        line.ticket,
        line.pr,
        line.brief,
        model=line.model,
        kept_out=kept_out,
        repo=line.repo,
        open_changes=open_changes,
        dev_read_prefix=dev_read_prefix,
        frozen_repos=frozen_repos,
        base_file=base_file,
        umbrella_tickets=umbrella_tickets,
    ) + (
        public_lab_refusals(line.brief, line.repo, public_repos, base_file)
        if base_file is not None
        else ()
    ):
        raise LaneQueueError(f"{line.lane} refused at intake: " + "; ".join(problems))
    return line


class ModelLineRefusal(BaseModel):
    """A file line the queue refused at load: its lane and ticket as far as its cells name them, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    ticket: str
    reason: str


def _cells_named(raw: str) -> tuple[str, str]:
    cells = raw.split("\t")
    lane = cells[0].strip() or NO_TICKET
    ticket = cells[1].strip() if len(cells) > 1 else ""
    return lane, ticket or NO_TICKET


def split_lines(
    text: str,
    kept_out: KeptOut | None = None,
    *,
    require_read_at: bool = False,
    open_changes: OpenChanges | None = None,
    dev_read_prefix: str = "",
    frozen_repos: Mapping[str, ModelFrozenRepo] | None = None,
    base_file: BaseFileReader | None = None,
    public_repos: Collection[str] = (),
    umbrella_tickets: Collection[str] | None = None,
) -> tuple[dict[str, str], tuple[ModelLineRefusal, ...]]:
    """The queue file's lines by lane name, and each refused line: one that is not a lane, one that the runner's brief check
    will certainly refuse (``queue_intake``), one with no Read at line when ``require_read_at``, or a name used for two lines. A refused line never stops the others."""
    out: dict[str, str] = {}
    refused: list[ModelLineRefusal] = []
    for raw in text.splitlines():
        if not raw.strip() or raw.startswith("#"):
            continue
        lane, ticket = _cells_named(raw)
        try:
            line = parse_line(
                raw,
                kept_out,
                open_changes,
                dev_read_prefix,
                frozen_repos,
                base_file,
                public_repos,
                umbrella_tickets,
            )
        except LaneQueueError as exc:
            refused.append(ModelLineRefusal(lane=lane, ticket=ticket, reason=str(exc)))
            continue
        if require_read_at and read_at(line.brief) is None:
            refused.append(
                ModelLineRefusal(
                    lane=lane,
                    ticket=ticket,
                    reason=f"{line.lane} has no Read at line; fix: {READ_AT_FIX}",
                )
            )
            continue
        if out.get(line.lane, raw) != raw:
            refused.append(
                ModelLineRefusal(
                    lane=lane,
                    ticket=ticket,
                    reason=f"two different lines are named {line.lane}",
                )
            )
        out[line.lane] = raw
    return out, tuple(refused)


def read_lines(text: str, kept_out: KeptOut | None = None) -> dict[str, str]:
    """The queue file's lines by lane name; any refused line (see ``split_lines``) refuses the whole read, each named."""
    out, refused = split_lines(text, kept_out)
    if refused:
        raise LaneQueueError("\n".join(r.reason for r in refused))
    return out


def queue_age(brief: str, placed: datetime) -> str | None:
    """The launch text's age line: when the brief's state was read, when the lane is placed, and the minutes between."""
    stamp = read_at(brief)
    if stamp is None:
        return None
    read = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    placed = placed.astimezone(UTC).replace(microsecond=0)
    minutes = int((placed - read).total_seconds() // 60)
    return (
        f"queue-age: read {stamp}, placed {placed.strftime('%Y-%m-%dT%H:%M:%SZ')}, {minutes} minutes; "
        "state claims are as of the read, re-measure each before acting"
    )


#: Every job carries this. Its change stays a draft until a second reader accepted it, and only the orchestrator marks it
#: ready; the words ending the first part are the ones the second-reader source reads to queue the reading (OMN-27838).
#: The second part says what to do when a change is a draft that only waits for a ready place.
DRAFT_HELD_LINE = (
    "second-reader: a change of this job is a draft (pr-create --draft) and stays one. A second reader who wrote none of "
    "the change accepts it first, and ONLY the orchestrator marks a change ready: no line marks a change ready or hands "
    "one off with needs=land itself, even where a step of this brief or of the runner says to hand off. While no second "
    "reader has accepted the head of a draft you finished, end outcome=done with an end row that carries "
    "pr=<repo>#<n> and head=<sha> cells and the words: wants a second reader from another lane.\n"
    "held-draft: a change the ready limit or a draft order keeps as a draft is not yours to mark ready or hand off. "
    "Do the useful work on it (repair a red, prove the head, post the proof), and when waiting is all that is left end "
    "outcome=done saying 'done, waits for the ready list', never blocked or partial."
)


def task_text(
    line: ModelLaneQueueLine,
    placed: datetime | None = None,
    rsd: ModelRsdSettings | None = None,
) -> str:
    """The brief, with the line's own pull request continued and every other one it names cited.

    A job with an OMN ticket then carries one ``rsd-version:`` line, which the runner copies onto its CLAIM and TERMINAL,
    and a version 2 code job its two steps, under ``rsd`` or the settings in force (OMN-28202). Every job is then told that
    its change stays a draft (``DRAFT_HELD_LINE``). With ``placed`` it ends
    with the age of the brief's ``Read at`` time."""
    text = re.sub(rf"(?m)^{VERSION_LINE_PREFIX.strip()}.*(?:\n|$)", "", line.brief)
    if added := delivers_line(line.brief):
        text += f"\n{added}"
    declared = set(_PR_DECLARED.findall(text))
    if line.pr != NO_PR and line.pr not in declared:
        text += f"\ncontinues-pr={line.pr}"
        declared.add(line.pr)
    for named in dict.fromkeys(_PR_NAMED.findall(line.brief)):
        if named not in declared:
            text += f"\ncites-pr={named}"
            declared.add(named)
    if re.fullmatch(r"OMN-\d+", line.ticket):
        decided = decide_rsd_version(
            ModelRsdVersionRequest(
                ticket=line.ticket,
                settings=rsd or load_rsd_settings(),
                code_job=not is_read_only(line.brief),
            )
        )
        text += "".join(f"\n{each}" for each in decided.launch_lines)
    text += f"\n{DRAFT_HELD_LINE}"
    age = None if placed is None else queue_age(line.brief, placed)
    return text + "\n" + (age + "\n" if age else "")


def _age(row: dict[str, Any], key: str, now: datetime) -> timedelta | None:
    stamp = row.get(key)
    return None if not stamp else now - datetime.fromisoformat(str(stamp))


def _line_of(queue: HandlerFloorFillWorkQueue, lane: str) -> ModelLaneQueueLine:
    document = queue.document(lane)
    if document is None:
        raise LaneQueueError(f"{lane} has no document")
    return parse_line(document, umbrella_tickets=queue.umbrella_tickets)


def _is_analysis_line(queue: HandlerFloorFillWorkQueue, lane: str) -> bool:
    """A line that no longer parses is not an analysis line: the intake refusal below handles it."""
    try:
        return bool(_ANALYSIS_KIND.search(_line_of(queue, lane).brief))
    except LaneQueueError:
        return False


def retire_gone_pr(
    queue: HandlerFloorFillWorkQueue,
    lane: str,
    placer: str,
    reader: GonePrReader,
    *,
    dry_run: bool = False,
) -> ModelGonePr | None:
    """Close a waiting line whose pull request is merged and refuse one whose request is closed: the runner starts a
    continued request only from its head branch, which a merged or closed request has deleted (exit 70, 18 of 102
    leased lines on 2026-12-15). None when the line stays: no request named is gone, the line is not a lane, or another
    holder has it. With ``dry_run`` the answer is given and nothing is written."""
    try:
        line = _line_of(queue, lane)
    except LaneQueueError:
        return None
    gone = first_gone(named_prs(line.pr, line.brief), reader)
    if gone is None:
        return None
    if dry_run:
        return gone
    if not queue.lease(lane, placer):
        return None
    if gone.state == MERGED:
        return gone if queue.complete(lane, placer, gone.reason) else None
    return gone if queue.refuse(lane, placer, gone.reason) else None


def retire_line(
    queue: HandlerFloorFillWorkQueue,
    lane: str,
    placer: str,
    reason: str,
    *,
    holds_claim: Callable[[str], bool],
    dry_run: bool = False,
) -> str:
    """Close the one stored line ``lane`` as refused with ``reason``; answers the state it was in.

    Raises ``LaneQueueError`` for a name that is not stored and for a line a lane holds: one already done (sent to a lane
    or finished), one a placer has a live lease on, or one ``holds_claim`` answers for. With ``dry_run`` the same checks
    run and no line is changed."""
    rows = queue.rows()
    if lane not in rows:
        raise LaneQueueError(f"{lane}: not a stored line")
    row = rows[lane]
    state = str(row.get("state", STATE_QUEUED))
    if state == STATE_DONE:
        raise LaneQueueError(f"{lane}: already done, it was sent to a lane or finished")
    if (holder := queue.live_holder(row)) is not None:
        raise LaneQueueError(f"{lane}: {holder} holds it claimed")
    if holds_claim(lane):
        raise LaneQueueError(
            f"{lane}: a lane holds it claimed (CLAIM with no TERMINAL)"
        )
    if not dry_run and not queue.retire(lane, placer, reason):
        raise LaneQueueError(f"{lane}: the line changed while it was read; run again")
    return state


def _told(
    on_refused: RefusedHook | None,
    queue: HandlerFloorFillWorkQueue,
    lane: str,
    reason: str,
) -> None:
    """Tell the hook of a line that ended refused; its ticket is read from the stored document's second cell."""
    if on_refused is None:
        return
    ticket = _cells_named(queue.document(lane) or "")[1]
    on_refused(lane, ticket, reason)


def _settle_unplaced(
    queue: HandlerFloorFillWorkQueue,
    placer: str,
    line: ModelLaneQueueLine,
    verdict: ModelPlacementVerdict,
    on_refused: RefusedHook | None,
) -> None:
    """Refuse a held line with the runner's words, or put it back with the repair and the wait its refusal names."""
    if verdict.action == "refuse":
        if queue.refuse(line.lane, placer, verdict.reason) and on_refused:
            on_refused(line.lane, line.ticket, verdict.reason)
        return
    if (verdict.brief, verdict.pr) != (line.brief, line.pr):
        repaired = {"brief": verdict.brief, "pr": verdict.pr}
        queue.put_document(line.lane, line.model_copy(update=repaired).raw)
    queue.release(
        line.lane,
        placer,
        verdict.reason,
        delay_seconds=verdict.delay_seconds,
        counted=verdict.counted,
    )


_ANALYSIS_KIND = re.compile(r"^[ \t]*kind:[ \t]*analysis[ \t]*$", re.MULTILINE)
_PR_CELL = re.compile(r"^[\w.-]+#\d+$")
#: The note key naming the lane whose block a re-sent brief answers; also the brief line the resend check reads.
BLOCKED_LANE_KEY = "addresses-block"


def end_brief(brief: str, note: Mapping[str, str]) -> str:
    """The line's own brief, one paragraph from the TERMINAL row it ended with, and the order to continue.

    An earlier paragraph is replaced, not stacked. A note of a blocked lane names it on an ``addresses-block=`` line,
    which the resend check reads; a brief that already has that line gets no second one. Its blocker and TERMINAL are
    quoted: they are the earlier lane's words, and the saved patch they name is not an input this brief requires.
    """
    base = brief.partition("\n\n" + END_MARK)[0]
    blocked = note.get(BLOCKED_LANE_KEY, "")
    if not blocked:
        paragraph = "; ".join(f"{key}: {value}" for key, value in note.items())
        return (
            f"{base}\n\n{END_MARK}: {paragraph}\n"
            "Continue, do not redo: read the pull request head and its open refusal first, then continue that pull request."
        )
    quoted = "\n".join(
        f"> {key}: {value}" for key, value in note.items() if key != BLOCKED_LANE_KEY
    )
    order = (
        "First step: remove the blocker quoted above before anything else. Resume from the saved patch or kept "
        "worktree the TERMINAL names when this host can read it; otherwise rebuild the change from the TERMINAL and say so."
    )
    if not re.search(
        rf"^{BLOCKED_LANE_KEY}={re.escape(blocked)}[ \t]*$", base, re.MULTILINE
    ):
        order = f"{BLOCKED_LANE_KEY}={blocked}\n{order}"
    return f"{base}\n\n{END_MARK}: blocked\n{quoted}\n{order}"


def end_line(line: ModelLaneQueueLine, note: Mapping[str, str]) -> ModelLaneQueueLine:
    """The line with its end paragraph; the pull request the row names becomes the line's continued one."""
    named = note.get("pr", "")
    pr = named if _PR_CELL.match(named) else line.pr
    return line.model_copy(update={"brief": end_brief(line.brief, note), "pr": pr})


def _carry_end(
    queue: HandlerFloorFillWorkQueue, lane: str, note: Mapping[str, str]
) -> None:
    """Re-send brief: ``end_line`` on the stored line."""
    queue.put_document(lane, end_line(_line_of(queue, lane), note).raw)


def _in_flight(
    row: Mapping[str, Any],
    placer: str,
    now: datetime,
    *,
    claimed: bool,
    settle: timedelta,
    grace: timedelta,
) -> bool:
    """Whether another pass holds this line, or it was sent and its lane may still be on its way to a CLAIM."""
    state = row.get("state")
    if state == STATE_DONE:
        placed = _age(dict(row), "placed_at", now)
        return (
            not claimed
            and placed is not None
            and placed <= grace
            and not str(row.get("reason", "")).startswith(
                (MERGED_REASON_PREFIX, ALREADY_MET_REASON_PREFIX)
            )
        )
    if state == STATE_REFUSED:
        return False
    started = _age(dict(row), "started_at", now)
    if started is not None and started < settle:
        return True
    until = row.get("expires_at")
    return (
        state == STATE_LEASED
        and row.get("holder") != placer
        and bool(until)
        and datetime.fromisoformat(str(until)) > now
    )


def _lines_in_flight(
    queue: HandlerFloorFillWorkQueue,
    rows: Mapping[str, Mapping[str, Any]],
    placer: str,
    claimed: Collection[str],
    now: datetime,
    *,
    settle: timedelta,
    grace: timedelta,
) -> list[ModelLaneQueueLine]:
    """The lines in flight: a second line of their ticket, or a second lane of their pull request, is never sent beside
    them."""
    lines: list[ModelLaneQueueLine] = []
    for lane, row in rows.items():
        if not _in_flight(
            row,
            placer,
            now,
            claimed=lane in claimed,
            settle=settle,
            grace=grace,
        ):
            continue
        with contextlib.suppress(LaneQueueError):
            lines.append(_line_of(queue, lane))
    return lines


def _repairs_draft(
    queue: HandlerFloorFillWorkQueue, lane: str, draft_pr: DraftPrReader
) -> bool:
    """Whether ``lane`` is a repair line of a change that is a draft now. A repair line is made only for a change that
    is not a draft, so its red checks were read before the change was held. A line that no longer parses is not one:
    the intake refusal handles it."""
    if not lane.startswith(LANE_PREFIX):
        return False
    try:
        line = _line_of(queue, lane)
    except LaneQueueError:
        return False
    return any(draft_pr(pr) for pr in named_prs(line.pr, line.brief))


def plan_tick(
    queue: HandlerFloorFillWorkQueue,
    *,
    placer: str,
    room: int,
    claimed: Collection[str],
    now: datetime,
    bounds: ModelLaneQueueBounds,
    crashed: Mapping[str, datetime] | None = None,
    gone_pr: GonePrReader | None = None,
    on_refused: RefusedHook | None = None,
    why: Mapping[str, str] | None = None,
    notes: Mapping[str, Mapping[str, str]] | None = None,
    on_queue_ended: Callable[[str, str, str], None] | None = None,
    no_host: Mapping[str, str] | None = None,
    host_state: Mapping[str, tuple[datetime, str]] | None = None,
    runner_refused: Mapping[str, tuple[datetime, int, str]] | None = None,
    busy_tickets: Collection[str] = (),
    pr_holders: Mapping[str, ModelPrHolder] | None = None,
    holders: Mapping[str, str] | None = None,
    draft_pr: DraftPrReader | None = None,
    places: ProtocolQueuePlaces,
) -> ModelLaneQueuePlan:
    """Lease this run's lines. ``claimed`` is every lane name that wrote a CLAIM inside the lookback.

    ``crashed`` maps a lane whose newest TERMINAL ended it unfinished (a crash, an outcome of partial, needs-pr-open or a
    lane error, or a block by a hook or gate that saved its work), later than its newest CLAIM, to that time: such a lane is not claimed, and its done line is reopened like a
    never-started one, counted by the same restarts. ``why`` names the reason per lane (``crashed`` or ``ended-<outcome>``)
    and ``notes`` the TERMINAL row's cells, which the re-sent brief carries with the order to continue. A line that ended a
    second time, or a ``kind: analysis`` line the first time, is closed and ``on_queue_ended(lane, ticket, outcome)`` told once.
    ``no_host`` maps a lane to the reason of its newest ``status=no-host`` STATUS row: a never-started line refused after the
    maximum sends carries it, not the bare phrase. ``host_state`` maps a lane to the stamp and status of its newest exit-75 STATUS
    row (``no-host`` among them) or of the host lane cap's refusal; a never-started line with one newer than its send is reopened at once and never spends a send: the hosts failed,
    not the line. From the ``bounds.max_host_state_ends``th in a row it waits ``bounds.host_state_delay_seconds`` first. ``gone_pr`` answers whether a pull request is merged or closed; a line continuing one that is never leased.
    ``runner_refused`` maps a lane to the stamp, exit code and words of its runner's refusal on the host: the line, already answered placed, gets the
    verdict a refused placement gets. ``busy_tickets`` are the tickets a running lane holds: no line of one is leased,
    nor a line of a ticket another pass holds or has sent and whose lane has not claimed yet. A line that writes to a
    pull request is also held by every live CLAIM naming it (``pr_holders``, of any starter and any ticket) and by a
    line writing to it that is leased or on its way. A second lane's line is held by its pull request instead of its
    ticket, and only by another second lane, live, leased or on its way. ``draft_pr`` answers
    whether a pull request is an open draft: a repair line (``q-pr-``) continuing one is not leased and stays queued
    until the change is ready again (OMN-27100). ``bounds.ordinary_places`` allows ordinary lines to start alongside P0
    only on independent pinned hosts. A line held by its ticket or pull request carries that reason on its row,
    with no attempt counted. ``holders`` names the running lane that holds each busy ticket and pull request, so the
    reason names it; a holding line or a line taken earlier in the plan is named the same way.
    """
    crashed = crashed or {}
    every_claim = set(claimed)
    why = why or {}
    notes = notes or {}
    claimed = set(claimed) - crashed.keys()
    settle = timedelta(seconds=bounds.settle_seconds)
    grace = timedelta(seconds=bounds.claim_grace_seconds)
    lookback = timedelta(seconds=bounds.claim_lookback_seconds)
    never_started: list[str] = []
    gave_up: list[str] = []
    # One reading of the queue answers every question below: the live store answers a key at a time (722 keys took 24 s).
    rows = queue.rows()
    changed: list[str] = []
    for lane, (at, code, said) in (runner_refused or {}).items():
        row = rows.get(lane) or {}
        age = _age(row, "placed_at", now)
        if row.get("state") != STATE_DONE or age is None or at <= now - age:
            continue
        if not queue.reopen(lane, "refused-on-host") or not queue.lease(lane, placer):
            continue
        line = _line_of(queue, lane)
        verdict = judge(
            line.brief,
            line.pr,
            code,
            said,
            attempts=int(row.get("attempts", 0)),
            max_attempts=bounds.max_attempts,
        )
        _settle_unplaced(queue, placer, line, verdict, on_refused)
        rows[lane] = queue.row(lane) or {}
        if verdict.action == "refuse":
            gave_up.append(lane)
    for lane, row in list(rows.items()):
        age = _age(row, "placed_at", now)
        # A crash older than the line's own last send is the lane's earlier life: the re-send gets its chance.
        placed = None if age is None else now - age
        crash_age = (
            now - crashed[lane]
            if lane in crashed and placed is not None and crashed[lane] > placed
            else None
        )
        reason = why.get(lane, "crashed") if crash_age is not None else "never-started"
        refused_by_host = (
            (host_state or {}).get(lane) if crash_age is None and placed else None
        )
        if refused_by_host is not None and refused_by_host[0] > (placed or now):
            reason = f"host-state: {refused_by_host[1]}"
        else:
            refused_by_host = None
        if (
            row.get("state") != STATE_DONE
            or age is None
            or (
                not crash_age < lookback
                if crash_age is not None
                else not (grace < age or refused_by_host is not None) or age >= lookback
            )
            or lane in claimed
            or (lane in crashed and crash_age is None)
            or str(row.get("reason", "")).startswith(
                (MERGED_REASON_PREFIX, ALREADY_MET_REASON_PREFIX)
            )
            or not queue.reopen(lane, reason, counted=refused_by_host is None)
        ):
            continue
        changed.append(lane)
        if (
            reason.startswith("ended-")
            and _is_analysis_line(queue, lane)
            and queue.lease(lane, placer)
        ):
            queue.complete(lane, placer, f"analysis-{reason}")
            if on_queue_ended is not None:
                on_queue_ended(
                    lane,
                    _cells_named(queue.document(lane) or "")[1],
                    reason.removeprefix("ended-"),
                )
            continue
        if (
            refused_by_host is not None
            and int(row.get("host_state_ends", 0)) + 1 >= bounds.max_host_state_ends
        ):
            ends = int(row.get("host_state_ends", 0)) + 1
            if queue.lease(lane, placer):
                queue.release(
                    lane,
                    placer,
                    f"{reason} after {ends} host-state ends",
                    delay_seconds=bounds.host_state_delay_seconds,
                    counted=False,
                )
            never_started.append(lane)
        elif refused_by_host is not None or (
            int(row.get("restarts", 0)) < bounds.max_restarts
        ):
            if crash_age is not None and reason != "crashed":
                # A line stored before today's intake rules stays reopened and the lease loop below refuses it.
                with contextlib.suppress(LaneQueueError):
                    _carry_end(queue, lane, notes.get(lane, {}))
            never_started.append(lane)
        elif queue.lease(lane, placer):
            sends = int(row.get("restarts", 0)) + 1
            reason = f"{reason} after {sends} sends"
            if reason.startswith("never-started") and (no_host or {}).get(lane):
                reason = f"{reason}: {(no_host or {})[lane]}"
            if queue.refuse(lane, placer, reason):
                if on_queue_ended is not None and why.get(lane, "").startswith(
                    "ended-"
                ):
                    on_queue_ended(
                        lane,
                        _cells_named(queue.document(lane) or "")[1],
                        why[lane].removeprefix("ended-"),
                    )
                else:
                    _told(on_refused, queue, lane, reason)
            gave_up.append(lane)

    for lane in changed:
        rows[lane] = queue.row(lane) or {}
    resumed = set(queue.held_by(placer, rows))
    # Only a send already in progress reserves room and a ticket before the ranked pass.
    started_lines = [
        _line_of(queue, lane) for lane in resumed if rows[lane].get("started_at")
    ]
    hosts = {line.lane: line.host for line in started_lines}
    holding = started_lines + _lines_in_flight(
        queue, rows, placer, every_claim, now, settle=settle, grace=grace
    )
    owners = places.owners(busy_tickets, holders, holding, pr_holders)
    already, unsettled, malformed = [], [], []
    pr_held: dict[str, str] = {}
    pr_merged: list[str] = []
    pr_closed: list[str] = []
    held_draft: list[str] = []
    waiting = queue.pending_ranks(rows)
    for lane in waiting:
        if lane in hosts:
            continue
        row = rows.get(lane) or {}
        if lane in claimed:
            if queue.lease(lane, placer) and queue.complete(lane, placer):
                already.append(lane)
            continue
        started = _age(row, "started_at", now)
        if started is not None and started < settle:
            unsettled.append(lane)
            continue
        if gone_pr is not None and (
            gone := retire_gone_pr(queue, lane, placer, gone_pr)
        ):
            if gone.state == MERGED:
                pr_merged.append(lane)
            else:
                pr_closed.append(lane)
                _told(on_refused, queue, lane, gone.reason)
            continue
        if draft_pr is not None and _repairs_draft(queue, lane, draft_pr):
            held_draft.append(lane)
            continue
        full = len(hosts) >= room
        try:
            line = _line_of(queue, lane)
        except LaneQueueError as exc:
            if (
                not full
                and queue.lease(lane, placer)
                and queue.refuse(lane, placer, str(exc))
            ):
                _told(on_refused, queue, lane, str(exc))
                malformed.append(lane)
            continue
        busy, by_pr, holder, pr = places.held(
            owners, lane, line.ticket, line.pr, line.brief
        )
        if pr:
            pr_held[lane] = f"{pr} held by {holder}"
        if not places.admit(
            queue,
            placer,
            lane,
            row,
            resumed=lane in resumed,
            busy=busy,
            by_pr=by_pr,
            full_reason=RUN_FULL if full else "",
            holder=holder,
        ):
            continue
        if started is not None:
            queue.clear_started(lane, placer)
        hosts[lane] = line.host
        places.take(owners, line)
    # Resumed leases use the same rank and age as freshly leased lines.
    order = places.handle(
        ModelQueuePlacesRequest(
            waiting=waiting,
            hosts=hosts,
            pool_host=bounds.pool_host,
            places=bounds.ordinary_places,
        )
    )
    # A line another lane claimed, or whose pull request merged, is finished rather than left unplaced.
    take = order.take
    finished = {*take, *already, *pr_merged}
    marked = [lane for lane in gave_up if queue.is_p0(lane)]
    p0_unplaced = tuple(
        ModelLaneQueueUnplaced(
            lane=lane,
            reason=places.not_taken(
                queue,
                lane,
                refused=STATE_REFUSED,
                unsettled=unsettled,
                held_draft=held_draft,
                full=len(take) >= room,
                room=room,
                now=now,
                owners=owners,
            ),
        )
        for lane in (*marked, *order.marked)
        if lane not in finished
    )
    return ModelLaneQueuePlan(
        placer=placer,
        take=take,
        start_groups=order.groups,
        room=room,
        leased=len(take),
        pending=len(set(waiting).difference(already, malformed, pr_merged, pr_closed)),
        already_claimed=tuple(already),
        never_started=tuple(never_started),
        gave_up=tuple(gave_up),
        unsettled=tuple(unsettled),
        malformed=tuple(malformed),
        held_draft=tuple(held_draft),
        pr_held=pr_held,
        pr_merged=tuple(pr_merged),
        pr_closed=tuple(pr_closed),
        p0_taken=order.p0_taken,
        p0_unplaced=p0_unplaced,
    )


def run_start(placer: str) -> datetime | None:
    """The scheduled start a run's id ends with (``...-2026-12-15T21:10:00Z``); None for a run with no stamp (a direct run)."""
    match = _RUN_START.search(placer)
    if match is None:
        return None
    return datetime.fromisoformat(match.group(1)).replace(tzinfo=UTC)


def start_until(
    placer: str,
    *,
    now: datetime,
    execution_seconds: int,
    activity_seconds: int,
    place_seconds: int,
) -> datetime:
    """The last moment a placement may start: a placement that starts then still ends inside the run.

    The run ends ``execution_seconds`` after its scheduled start and this step's own activity ``activity_seconds`` after it
    began (a run with no stamped start has only the second). A placement takes at most ``place_seconds``.
    """
    end = now + timedelta(seconds=activity_seconds)
    scheduled = run_start(placer)
    if scheduled is not None:
        end = min(end, scheduled + timedelta(seconds=execution_seconds))
    return end - timedelta(seconds=place_seconds)


def placement_shortfall(
    *, placed: int, room: int, pending: int, percent: int, stopped_by: str
) -> str:
    """Empty when the run placed enough, else the reading that names it: placed against what room and pending allowed.

    A run is far below when it placed under ``percent`` of ``min(room, pending)``: the lines the ceiling had room for and the
    queue had waiting. 2026-12-15 the fill placed 3.2 of 31 and no reading said so.
    """
    possible = min(room, pending)
    if possible == 0 or placed * 100 >= percent * possible:
        return ""
    return (
        f"placed {placed} of {possible} possible (room {room}, pending {pending}), "
        f"under {percent} percent; stopped by {stopped_by}"
    )


class _Room:
    """The lines a run may still place: it starts lines until ``target`` of them are placed, never holding or placing more
    than ``limit`` at once. A refused line gives its slot to the next one, and a line waits only while a slot may come back
    from one being placed. With ``limit`` above ``target`` the refusals of a wave do not each cost a second wave."""

    def __init__(self, target: int, limit: int) -> None:
        self._target = target
        self._limit = max(target, limit)
        self._held = 0
        self._placing = 0
        self._changed = Condition()

    def _free(self) -> bool:
        return self._held < self._target and self._held + self._placing < self._limit

    def take(self) -> bool:
        with self._changed:
            self._changed.wait_for(
                lambda: self._free() or self._held >= self._target or self._placing == 0
            )
            if not self._free():
                return False
            self._placing += 1
            return True

    def settle(self, *, placed: bool) -> None:
        with self._changed:
            self._placing -= 1
            self._held += 1 if placed else 0
            self._changed.notify_all()


def launch_tick(
    plan: ModelLaneQueuePlan,
    queue: HandlerFloorFillWorkQueue,
    place: Placer,
    bounds: ModelLaneQueueBounds,
    *,
    start_by: datetime,
    now: Callable[[], datetime],
    on_refused: RefusedHook | None = None,
    fill: int | None = None,
    limit: int | None = None,
    already_met: AlreadyMet | None = None,
    empty_endings: EmptyEndings | None = None,
    resend: ResendGuard | None = None,
    attempt_noted: Callable[[str, int], None] | None = None,
) -> ModelLaneQueueLaunch:
    """Place the leased lines and settle each, until ``start_by``: no placement starts after it, and its line goes back
    uncounted. Lines start until ``fill`` are placed (every leased one when it is None), so a run may lease more lines than its
    room: a refused line's slot goes to the next, and the lines left over go back uncounted. ``limit`` is the most lines
    placed or being placed at once, ``fill`` when None; a caller whose ceiling is above its floor passes the ceiling's room,
    so more lines are tried side by side and the run may pass ``fill`` by the lines already in flight, never ``limit``. A worker that finishes a line takes the next leased one, so a refused line costs only its own attempt. Once
    ``bounds.max_stop_answers_in_a_row`` placements in a row find no host, or that this host cannot place, the lines not
    yet started go back; a placed line starts the count again. A host-pinned line that finds no host asked one host
    only, so it is not counted."""
    if bounds.max_parallel is None:
        raise LaneQueueError(
            "max_parallel was not read from the settings store: nothing is placed"
        )
    stopped = Event()
    stop_answers = 0
    counting = Lock()
    out_of_time = Event()
    started: list[str] = []
    target = plan.leased if fill is None else fill
    room = _Room(target, target if limit is None else limit)

    def one(lane: str) -> ModelLaneQueuePlacement:
        if not room.take():
            queue.release(lane, plan.placer, RUN_FULL, counted=False)
            return ModelLaneQueuePlacement(
                lane=lane, outcome="release", reason=RUN_FULL
            )
        held = False
        try:
            settled = tried(lane)
            # A placement that gave no answer may have started its lane, so its slot stays taken.
            held = settled.outcome in ("placed", "unsettled")
            return settled
        finally:
            room.settle(placed=held)

    def count(verdict: ModelPlacementVerdict, host: str) -> None:
        nonlocal stop_answers
        with counting:
            if verdict.action == "placed":
                stop_answers = 0
            elif verdict.stops_run and (
                verdict.reason != NO_HOST or host == bounds.pool_host
            ):
                stop_answers += 1
                if stop_answers >= bounds.max_stop_answers_in_a_row:
                    stopped.set()

    def tried(lane: str) -> ModelLaneQueuePlacement:
        def said(
            outcome: str, reason: str = "", code: int | None = None
        ) -> ModelLaneQueuePlacement:
            return ModelLaneQueuePlacement(
                lane=lane, outcome=outcome, reason=reason, exit_code=code
            )

        row = queue.row(lane) or {}
        if row.get("state") != STATE_LEASED or row.get("holder") != plan.placer:
            return said("already-settled", str(row.get("state", "")))
        if row.get("started_at"):
            # This step ran before and died between the start and the answer: the next plan reads the ledger for it.
            return said("unsettled", "an earlier attempt of this step started it")
        if stopped.is_set():
            queue.release(lane, plan.placer, RUN_STOPPED, counted=False)
            return said("release", RUN_STOPPED)
        if out_of_time.is_set() or now() > start_by:
            out_of_time.set()
            queue.release(lane, plan.placer, RUN_OUT_OF_TIME, counted=False)
            return said("release", RUN_OUT_OF_TIME)
        line = _line_of(queue, lane)
        if resend is not None and (ruled := resend(line, start_by)):
            if ruled.outcome != RESEND_REFUSED:
                queue.release(lane, plan.placer, ruled.reason, counted=False)
                return said(ruled.outcome, ruled.reason)
            if not queue.refuse(lane, plan.placer, ruled.reason):
                return said("lost-lease")
            if on_refused:
                on_refused(lane, line.ticket, ruled.reason)
            return said(RESEND_REFUSED, ruled.reason)
        if empty_endings is not None and (why := empty_endings(line, start_by)):
            if not queue.refuse(lane, plan.placer, why):
                return said("lost-lease")
            if on_refused:
                on_refused(lane, line.ticket, why)
            return said(REFUSED_EMPTY, why)
        if already_met is not None:
            met = already_met(line, start_by, lambda: queue.renew(lane, plan.placer))
            if met:
                # The lease was renewed just before the row, for longer than a ledger write may take.
                if not queue.complete(lane, plan.placer, met):
                    return said("lost-lease", "its already-met row was written")
                return said(ALREADY_MET, met)
        # The reading may have taken past start_by; release before placing.
        if now() > start_by and queue.release(
            lane, plan.placer, RUN_OUT_OF_TIME, counted=False
        ):
            out_of_time.set()
            return said("release", RUN_OUT_OF_TIME)
        if not queue.mark_started(lane, plan.placer):
            return said("lost-lease")
        started.append(lane)
        if attempt_noted is not None:
            with contextlib.suppress(Exception):
                attempt_noted(lane, int(row.get("attempts", 0)) + 1)
        answer = place(line)
        if answer is None:
            return said("unsettled", "the placement gave no answer in its time")
        code, output = answer
        verdict = judge(
            line.brief,
            line.pr,
            code,
            output,
            attempts=int(row.get("attempts", 0)),
            max_attempts=bounds.max_attempts,
        )
        count(verdict, line.host)
        if verdict.action == "placed":
            queue.complete(lane, plan.placer)
        else:
            _settle_unplaced(queue, plan.placer, line, verdict, on_refused)
        return said(verdict.action, verdict.reason, code)

    # The tick leases past its target. Do not let a later rank take room still needed by a pending placement.
    # The fill tick can remove held lines after planning, so only launch members of the final take.
    selected = set(plan.take)
    groups = plan.start_groups or (
        plan.p0_taken,
        tuple(lane for lane in plan.take if lane not in plan.p0_taken),
    )
    with ThreadPoolExecutor(bounds.max_parallel) as pool:
        placements = tuple(
            result
            for group in groups
            for result in pool.map(one, (lane for lane in group if lane in selected))
        )
    placed = sum(1 for p in placements if p.outcome == "placed")
    # A line that was already met, or refused (empty endings, a blocked resend), waits for no placement.
    waiting = plan.pending - sum(
        1
        for p in placements
        if p.outcome in (ALREADY_MET, REFUSED_EMPTY, RESEND_REFUSED)
    )
    stopped_by = (
        STOPPED_BY_HOST
        if stopped.is_set()
        else STOPPED_BY_DEADLINE
        if out_of_time.is_set()
        else STOPPED_BY_DONE
    )
    return ModelLaneQueueLaunch(
        placed=placed,
        room=plan.room if fill is None else fill,
        leased=plan.leased,
        pending=plan.pending,
        attempted=len(started),
        stopped_by=stopped_by,
        shortfall=placement_shortfall(
            placed=placed,
            room=plan.room if fill is None else fill,
            pending=waiting,
            percent=bounds.shortfall_percent,
            stopped_by=stopped_by,
        ),
        placements=placements,
        p0_unplaced=plan.p0_unplaced
        + tuple(
            ModelLaneQueueUnplaced(lane=p.lane, reason=p.reason or p.outcome)
            for p in placements
            if p.lane in plan.p0_taken and p.outcome not in ("placed", ALREADY_MET)
        ),
    )
