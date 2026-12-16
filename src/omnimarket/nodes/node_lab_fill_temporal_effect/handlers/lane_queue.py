# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane queue fill's two steps over the shared work queue (OMN-26962).

A line is one lane to place, tab separated: lane, ticket, repo, host, pr (``-`` for none), brief (a literal ``\\n`` is a
line break) and model (empty for sonnet). The lines live in the fill's shared store, one lease per line, so any lab host
reads the same queue and no file on one machine holds it.

The plan step reopens a placed line whose lane never wrote its CLAIM, closes a line whose lane already claimed (another
fill sent it), and leases at most ``room`` lines, one per ticket. The launch step marks each line started, places it and
settles it. Either step may run again after its worker died: a repeated plan resumes the leases its run holds, and a line
that was started but not settled is never started again until the ledger shows, after ``settle_seconds``, that no lane
of its name claimed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    STATE_DONE,
    STATE_LEASED,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    judge,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    READ_AT_FIX,
    intake_problems,
    read_at,
)

COLUMNS = ("lane", "ticket", "repo", "host", "pr", "brief", "model")
DEFAULT_MODEL = "sonnet"
NO_PR = "-"
RUN_STOPPED = "not tried: an earlier line of the run found no host or a host fault"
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


class ModelLaneQueuePlan(BaseModel):
    """The plan step's answer: the lanes this run leased, and what it read on the way."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    placer: str
    take: tuple[str, ...] = ()
    room: int = Field(ge=0)
    pending: int = Field(ge=0)
    already_claimed: tuple[str, ...] = ()
    never_started: tuple[str, ...] = ()
    gave_up: tuple[str, ...] = ()
    unsettled: tuple[str, ...] = ()
    malformed: tuple[str, ...] = ()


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
    placements: tuple[ModelLaneQueuePlacement, ...] = ()


class ModelLaneQueueBounds(BaseModel):
    """The contract's bounds of the two steps."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_per_tick: int = Field(ge=1)
    max_parallel: int = Field(ge=1)
    max_attempts: int = Field(ge=1)
    #: A started line with no CLAIM is left alone this long: its runner may still be placing the lane.
    settle_seconds: int = Field(ge=1)
    #: A placed line with no CLAIM after this long never started; older than ``claim_lookback_seconds`` it is not judged.
    claim_grace_seconds: int = Field(ge=1)
    claim_lookback_seconds: int = Field(ge=1)
    max_restarts: int = Field(ge=0)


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


def parse_line(text: str) -> ModelLaneQueueLine:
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
    if problems := intake_problems(line.ticket, line.pr, line.brief):
        raise LaneQueueError(f"{line.lane} refused at intake: " + "; ".join(problems))
    return line


def read_lines(text: str, *, require_read_at: bool = False) -> dict[str, str]:
    """The queue file's lines by lane name; a line that is not a lane, a line the runner's brief check is sure to refuse
    (``queue_intake``), or a name used for two lines, refuses the load, with every such line named."""
    out: dict[str, str] = {}
    refused: list[str] = []
    for raw in text.splitlines():
        if not raw.strip() or raw.startswith("#"):
            continue
        try:
            line = parse_line(raw)
        except LaneQueueError as exc:
            refused.append(str(exc))
            continue
        if require_read_at and read_at(line.brief) is None:
            refused.append(f"{line.lane} has no Read at line; fix: {READ_AT_FIX}")
            continue
        if out.get(line.lane, raw) != raw:
            refused.append(f"two different lines are named {line.lane}")
        out[line.lane] = raw
    if refused:
        raise LaneQueueError("\n".join(refused))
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


def task_text(line: ModelLaneQueueLine, placed: datetime | None = None) -> str:
    """The brief, with the line's own pull request continued and every other one it names cited.

    With ``placed`` it ends with the age of the brief's ``Read at`` time."""
    text = line.brief
    declared = set(_PR_DECLARED.findall(text))
    if line.pr != NO_PR and line.pr not in declared:
        text += f"\ncontinues-pr={line.pr}"
        declared.add(line.pr)
    for named in dict.fromkeys(_PR_NAMED.findall(line.brief)):
        if named not in declared:
            text += f"\ncites-pr={named}"
            declared.add(named)
    age = None if placed is None else queue_age(line.brief, placed)
    return text + "\n" + (age + "\n" if age else "")


def _age(row: dict[str, Any], key: str, now: datetime) -> timedelta | None:
    stamp = row.get(key)
    return None if not stamp else now - datetime.fromisoformat(str(stamp))


def _line_of(queue: HandlerFloorFillWorkQueue, lane: str) -> ModelLaneQueueLine:
    document = queue.document(lane)
    if document is None:
        raise LaneQueueError(f"{lane} has no document")
    return parse_line(document)


def plan_tick(
    queue: HandlerFloorFillWorkQueue,
    *,
    placer: str,
    room: int,
    claimed: Collection[str],
    now: datetime,
    bounds: ModelLaneQueueBounds,
    crashed: Mapping[str, datetime] | None = None,
) -> ModelLaneQueuePlan:
    """Lease this run's lines. ``claimed`` is every lane name that wrote a CLAIM inside the lookback.

    ``crashed`` maps a lane whose newest TERMINAL is a crash, later than its newest CLAIM, to that time: such a lane
    is not claimed, and its done line is reopened like a never-started one, counted by the same restarts.
    """
    crashed = crashed or {}
    claimed = set(claimed) - crashed.keys()
    settle = timedelta(seconds=bounds.settle_seconds)
    grace = timedelta(seconds=bounds.claim_grace_seconds)
    lookback = timedelta(seconds=bounds.claim_lookback_seconds)
    room = min(room, bounds.max_per_tick)
    never_started: list[str] = []
    gave_up: list[str] = []
    for lane, row in queue.rows().items():
        age = _age(row, "placed_at", now)
        # A crash older than the line's own last send is the lane's earlier life: the re-send gets its chance.
        placed = None if age is None else now - age
        crash_age = (
            now - crashed[lane]
            if lane in crashed and placed is not None and crashed[lane] > placed
            else None
        )
        why = "crashed" if crash_age is not None else "never-started"
        if (
            row.get("state") != STATE_DONE
            or age is None
            or (
                not crash_age < lookback
                if crash_age is not None
                else not grace < age < lookback
            )
            or lane in claimed
            or (lane in crashed and crash_age is None)
            or not queue.reopen(lane, why)
        ):
            continue
        if int(row.get("restarts", 0)) < bounds.max_restarts:
            never_started.append(lane)
        elif queue.lease(lane, placer):
            sends = int(row.get("restarts", 0)) + 1
            queue.refuse(lane, placer, f"{why} after {sends} sends")
            gave_up.append(lane)

    take = list(queue.held_by(placer))
    tickets = {_line_of(queue, lane).ticket for lane in take}
    already, unsettled, malformed = [], [], []
    for lane in queue.pending():
        if lane in take:
            continue
        row = queue.row(lane) or {}
        if lane in claimed:
            if queue.lease(lane, placer) and queue.complete(lane, placer):
                already.append(lane)
            continue
        started = _age(row, "started_at", now)
        if started is not None and started < settle:
            unsettled.append(lane)
            continue
        if len(take) >= room:
            continue
        try:
            line = _line_of(queue, lane)
        except LaneQueueError as exc:
            if queue.lease(lane, placer) and queue.refuse(lane, placer, str(exc)):
                malformed.append(lane)
            continue
        if line.ticket in tickets or not queue.lease(lane, placer):
            continue
        if started is not None:
            queue.clear_started(lane, placer)
        take.append(lane)
        tickets.add(line.ticket)
    return ModelLaneQueuePlan(
        placer=placer,
        take=tuple(take),
        room=room,
        pending=len(queue.pending()),
        already_claimed=tuple(already),
        never_started=tuple(never_started),
        gave_up=tuple(gave_up),
        unsettled=tuple(unsettled),
        malformed=tuple(malformed),
    )


def launch_tick(
    plan: ModelLaneQueuePlan,
    queue: HandlerFloorFillWorkQueue,
    place: Placer,
    bounds: ModelLaneQueueBounds,
) -> ModelLaneQueueLaunch:
    """Place every leased line once and settle it. Once a placement finds no host, or that this host cannot place, the
    lines not yet started go back."""
    stopped = Event()

    def one(lane: str) -> ModelLaneQueuePlacement:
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
        line = _line_of(queue, lane)
        if not queue.mark_started(lane, plan.placer):
            return said("lost-lease")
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
        if verdict.action == "placed":
            queue.complete(lane, plan.placer)
        elif verdict.action == "refuse":
            queue.refuse(lane, plan.placer, verdict.reason)
        else:
            if verdict.stops_run:
                stopped.set()
            if (verdict.brief, verdict.pr) != (line.brief, line.pr):
                queue.put_document(
                    lane,
                    line.model_copy(
                        update={"brief": verdict.brief, "pr": verdict.pr}
                    ).raw,
                )
            queue.release(
                lane,
                plan.placer,
                verdict.reason,
                delay_seconds=verdict.delay_seconds,
                counted=verdict.counted,
            )
        return said(verdict.action, verdict.reason, code)

    with ThreadPoolExecutor(bounds.max_parallel) as pool:
        placements = tuple(pool.map(one, plan.take))
    return ModelLaneQueueLaunch(
        placed=sum(1 for p in placements if p.outcome == "placed"),
        placements=placements,
    )


def place_argv(
    launch_prefix: Sequence[str],
    python: str,
    runner: str,
    line: ModelLaneQueueLine,
    task_file: str,
    place_flags: Sequence[str],
) -> list[str]:
    """The remote-lane runner's ``place`` command for one line."""
    argv = [
        *launch_prefix,
        python,
        runner,
        "place",
        "--lane",
        line.lane,
        "--ticket",
        line.ticket,
        "--repo",
        line.repo,
        "--host",
        line.host,
        "--task-file",
        task_file,
        "--model",
        line.model.partition(":")[0],
        *place_flags,
    ]
    if line.pr != NO_PR:
        argv += [
            "--continues-pr",
            line.pr,
            "--start-arg=--pr",
            f"--start-arg={line.pr}",
        ]
    return argv
