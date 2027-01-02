# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Per-arm outcomes of the RSD adoption comparison, from ledger rows and the sources beside them (OMN-28005).

RULING 2026-12-20T23:26:29Z: new work runs the RSD process, a deterministic holdout of one ticket in five runs the
current process unchanged, and the two are measured. The lane brief writes ``arm=rsd``, ``arm=control`` or ``arm=none`` on the
lane's CLAIM; this node groups tickets by that cell, joins each ticket to its hand-off, lane-hours, pull requests, delegation
receipts and reopen read, and states the pre-registered primary outcome per arm with its counts. The current process before the
adoption is the baseline, read from the same rows. The node decides no arm: the arm is the lane brief's pure function, and a
CLAIM whose arm disagrees with its ticket number is only reported (``assignment_violations``).

Canonical definition-B shape ``handle(ModelRsdArmOutcomesRequest) -> ModelRsdArmOutcomesResult``. Pure: it reads no clock, file,
network or protocol; every window comes from ``config.rsd_arm`` of this node's contract. A source nobody read prints ``unread``
and is never zero.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.handlers.ledger_row_grammar import parse_row
from omnimarket.nodes.node_rsd_arm_outcomes_compute.handlers.closing_rows import (
    decide_closing_row,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_closing_cause import (
    EnumClosingCauseState,
    ModelClosingCause,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_rsd_arm_outcomes import (
    EnumClosingRefusal,
    EnumComparisonState,
    EnumRsdArm,
    EnumRsdVersionVerdict,
    ModelArmReport,
    ModelBlockedOutcome,
    ModelClaimStart,
    ModelClosingFacts,
    ModelClosingRefusalCount,
    ModelComparison,
    ModelPrFact,
    ModelRsdArmOutcomesConfig,
    ModelRsdArmOutcomesRequest,
    ModelRsdArmOutcomesResult,
    ModelRsdVersionReport,
    ModelUnmatchedClosingRow,
)

PRIMARY_OUTCOME = (
    "tickets merged with every required check green and no reopen in 7 days, per lane-hour "
    "(clean tickets / lane-hours of tickets first claimed at least 14 days ago, with n, the clean count and the lane-hours beside it)"
)
_UNREAD = "unread"
# The spellings a closing row names its start with.
_CLAIM_NAME_CELLS = ("closes-CLAIM", "closes-claim", "closes")
_RSD_CELLS = ("rsd-check", "rsd-build", "rsd-measure")
_ROW_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \| ([A-Z][A-Z-]*) \| (.*)$"
)
_CELL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)=(.*)$", re.DOTALL)
_TICKET_RE = re.compile(r"OMN-([0-9]+)")
_REFUSED_RE = re.compile(r"handoff[ -]refused|NOT-READY", re.IGNORECASE)
_ARMS_IN_ORDER = (
    EnumRsdArm.BASELINE,
    EnumRsdArm.RSD,
    EnumRsdArm.CONTROL,
)
_LISTED_VIOLATIONS = 50
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
# The rsd= values the lane runner writes (omnimarket's rsd_version settings), in the order the lines print.
_VERSIONS = ("control", "1.1", "2")
_BASE_VERSION = "1.1"
_NEW_VERSION = "2"
_PR_RE = re.compile(r"(?:[A-Za-z0-9_.-]+/)?([A-Za-z0-9_.-]+)#([0-9]+)")
_READY_RE = re.compile(r"READY\b")
# A job whose work was already done says so on its TERMINAL; a line the check before sending ends has no job, only a STATUS row.
_NO_CHANGE_RE = re.compile(r"NO-CHANGE\b")
_ALREADY_MET_STATE = "already-met"
# The answers of the check before hand-over, as a job's TERMINAL writes them in rsd-handover=. CANNOT-CHECK says nothing about
# the change, so it is counted apart from NOT-READY.
_HANDOVER_RE = re.compile(r"(READY|NOT-READY|CANNOT-CHECK)\b")

_PrKey = tuple[str, int]


def _stamp(at: datetime | None) -> str:
    return _UNREAD if at is None else at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Row(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    at: AwareDatetime
    kind: str
    cells: dict[str, str]
    text: str
    claim_names: tuple[
        str, ...
    ] = ()  # read in row order before the cells become a map, so a repeated name is kept
    line: int = 0  # 1-based place in the lines read
    cause: ModelClosingCause | None = (
        None  # TERMINAL rows only, read from the ordered cells
    )

    def tickets(self) -> tuple[str, ...]:
        raw = self.cells.get("tickets") or self.cells.get("ticket", "")
        return tuple(
            t for t in (c.strip() for c in raw.split(",")) if _TICKET_RE.fullmatch(t)
        )


# In the order that names the source cell when several hold the same cause.
_CAUSE_CELLS = ("blocker", "cause", "reason")
# The spellings a cell uses to say it holds nothing, as the lane result sweep reads them.
_EMPTY = frozenset({"", "none", "-", "n/a", "null"})
_STATUS_WORDS = frozenset(
    {
        "blocked",
        "failed",
        "partial",
        "done",
        "unknown",
        "partial-unstated",
        "blocked-unstated",
    }
)
# A clause that opens with one of these is an instruction, unless it goes on to say what failed.
_VERBS = (
    "run|rerun|re-run|read|re-read|confirm|apply|open|wait|install|get|decide|add|send|rebase|retry|verify|ask|write|"
    "finish|prove|measure|update"
)
# These also open a cause ("merge conflict", "commit hook refused"), so they are an instruction only before an object.
_NOUN_VERBS = (
    "arm|build|check|commit|deploy|dispatch|file|fix|hand|land|merge|post|publish|push|repair|replay|restart|trigger|"
    "flip|mark|set|close|reopen|remove|change|move|bump|switch|start|stop|enable|declare|register|provide|create|clear|"
    "resolve|give|place|grant"
)
_OBJECT = r"(?:the|a|an|this|that|these|those|it|its|them|and|both|all|each|again|(?:PR\s+)?[\w./-]*#\d+)"
# A commit id named as the thing to act on. Only what reads on as a step may follow it, so that "commit <id> is not
# pushed" stays a cause.
_COMMIT = (
    r"(?:(?:head|commit|sha|revision|branch)\s+)?`?(?=[0-9a-f]*\d)[0-9a-f]{7,40}`?"
    r"(?=$|\s*[,(]|\s+(?:to|from|and|then)(?![\w-]))"
)
_PREPOSITION = r"(?:for|on|to|until|whether|if|that|against|before|after)"
# The words by which a clause that opens with a verb says it is a cause after all ("read timed out"). They count only
# in the clause's opening words: further on they belong to what the instruction is about.
_FAILURE_RE = re.compile(
    r"(?<![\w-])(?:refus\w*|fail\w*|conflict\w*|error\w*|timed out|timeout|red|stale|unset|unread|missing|denied|reject\w*|"
    r"violat\w*|answered|blocked|cannot|could not|exit \d+)\b",
    re.IGNORECASE,
)
_OPENING_WORDS = 6
_OPENING_END_RE = re.compile(r"[,(:]|\s(?:once|when|and)\s")
_RUN_ID_RE = re.compile(r"^run \d{2,}\b", re.IGNORECASE)
_NEXT_OPENING_RE = re.compile(
    r"^(?:(?:next|then|to (?:unblock|clear|fix|land|finish|resolve|proceed|continue)|someone|(?:the )?launching host|"
    r"wants|after|once|left:)(?![\w-])"
    r"|(?:it|this) (?:needs|should|must|has to)\b"
    r"|(?:the )?next (?:lane|step|writer|reader|worker|move|action)\b"
    r"|(?:the )?(?:operator|orchestrator|owner) (?:places|gives|decides|runs|adds|grants|sets|must|should|needs to|has to)\b"
    rf"|(?:{_VERBS}|{_NOUN_VERBS})\s+{_OBJECT}(?=[\s,]|$)"
    rf"|(?!commit\s)(?:{_NOUN_VERBS})\s+{_COMMIT}"
    rf"|(?:move|bump|switch|set|change)(?:\s+[\w.-]+){{1,4}}?\s+to\s+{_COMMIT}"
    rf"|hand (?:off|over)\s+{_OBJECT}(?=[\s,]|$)"
    r"|check (?:whether|if)(?![\w-]))",
    re.IGNORECASE,
)
_VERB_OPENING_RE = re.compile(rf"^(?:{_VERBS})(?=\s|$)", re.IGNORECASE)
_VERB_PREPOSITION_RE = re.compile(
    rf"^(?:{_VERBS})\s+{_PREPOSITION}(?=\s|$)", re.IGNORECASE
)
_INLINE_NEXT_RE = re.compile(
    rf"(?:\bnext(?:[ -]step)?\s*[:=]|[,(]\s*next step\b|[,(:]\s*to unblock\b|"
    rf"(?:,|\()\s*(?:and\s+)?then\s+(?:{_VERBS}|{_NOUN_VERBS})(?=\s|$))",
    re.IGNORECASE,
)
# Other objects a step names. A failure word in the opening words keeps such a clause as a cause.
_STEP_OBJECT_RE = re.compile(
    rf"^(?:{_NOUN_VERBS})"
    r"(?:\s+(?:(?:branch\s+)?`|origin/|one (?:of|request)(?![\w-])|AC\d|points? \d|line \d|who |or (?=[a-z]))"
    rf"|(?:\s*\([^)]*\))?,\s*(?:{_NOUN_VERBS})(?![\w-]))",
    re.IGNORECASE,
)
_CLAUSE_RE = re.compile(r";|(?<=\w[\w)`])\.\s+|\s+(?:—|--)\s+")
_TRAILING = " .,;:!—-"
# What is left open in front of a next step that was cut off.
_OPENERS = _TRAILING + "(["


def _is_next_step(clause: str) -> bool:
    if _NEXT_OPENING_RE.match(clause) or _VERB_PREPOSITION_RE.match(clause):
        return True
    if _STEP_OBJECT_RE.match(clause):
        opening = clause.split()[:_OPENING_WORDS]
    elif _VERB_OPENING_RE.match(clause) and not _RUN_ID_RE.match(clause):
        opening = _OPENING_END_RE.split(clause, maxsplit=1)[0].split()[:_OPENING_WORDS]
    else:
        return False
    return not _FAILURE_RE.search(" ".join(opening))


def _cause_of(value: str) -> str:
    """The words of ``value`` that name a cause: what stands before the first next step, or nothing."""
    text = " ".join(value.split())
    if text.casefold() in _EMPTY:
        return ""
    inline = _INLINE_NEXT_RE.search(text)
    if inline is not None:
        text = text[: inline.start()].rstrip(_OPENERS)
    clauses: list[str] = []
    for raw in _CLAUSE_RE.split(text):
        clause = raw.strip(_TRAILING)
        if not clause:
            continue
        if _is_next_step(clause):
            break
        clauses.append(clause)
    cause = "; ".join(clauses)
    return "" if cause.casefold() in _STATUS_WORDS else cause


def _named(
    cell: str, cause: str, normalise: Callable[[str], str] | None
) -> ModelClosingCause:
    """The reading of one cause, its label normalised by the lane result sweep's normaliser when the caller hands it in."""
    text = cause if normalise is None else normalise(cause)
    label = " ".join(text.casefold().split()).rstrip(_TRAILING)
    return ModelClosingCause(
        state=EnumClosingCauseState.NAMED,
        label=label,
        source_cell=cell,
        cause=cause,
        repair_key=label,
    )


def read_closing_cause(
    row: str, normalise: Callable[[str], str] | None = None
) -> ModelClosingCause:
    """The cause one closing row names, the cell it was read from, or that it cannot be told (OMN-28587).

    Only the ``blocker``, ``cause`` and ``reason`` cells name a cause. No other cell and no free text is read, so a job's
    name, actor, host or route cannot change the label. Words about the next step are cut off, and two different causes
    give no label at all. It reads one row and starts no repair.
    """
    parsed = parse_row(row.strip())
    found: list[ModelClosingCause] = []
    if parsed is not None:
        # The ordered cells, not the field map: a cell name that stands twice keeps both values.
        cells = [c.partition("=") for c in parsed.cells]
        for name in _CAUSE_CELLS:
            for key, equals, value in cells:
                if equals and key.strip() == name and (cause := _cause_of(value)):
                    found.append(_named(name, cause, normalise))
    if not found:
        return ModelClosingCause(state=EnumClosingCauseState.CANNOT_TELL)
    if len({reading.label for reading in found}) > 1:
        return ModelClosingCause(state=EnumClosingCauseState.AMBIGUOUS)
    return found[0]


def parse_rows(lines: Iterable[str]) -> tuple[_Row, ...]:
    """The ledger rows among ``lines`` in time order (a line that is no row is skipped; the first cell of a name wins).

    Rows of one instant keep the order of the source. A CLAIM or TERMINAL delivered twice is one row.
    """
    rows: list[_Row] = []
    delivered: set[tuple[str, ...]] = set()
    for number, line in enumerate(lines, start=1):
        match = _ROW_RE.match(line.strip())
        if not match:
            continue
        cells: dict[str, str] = {}
        text = ""
        names: list[str] = []
        for cell in (c.strip() for c in match.group(3).split(" | ")):
            named = _CELL_RE.match(cell)
            if named:
                if named.group(1) in _CLAIM_NAME_CELLS:
                    names.append(named.group(2).strip())
                cells.setdefault(named.group(1), named.group(2).strip())
            else:
                text = cell
        if match.group(2) in ("CLAIM", "TERMINAL"):
            identity = _source_identity(match, cells, names)
            if identity in delivered:
                continue
            delivered.add(identity)
        rows.append(
            _Row(
                at=datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=UTC
                ),
                kind=match.group(2),
                cells=cells,
                text=text,
                claim_names=tuple(names),
                line=number,
                cause=read_closing_cause(line)
                if match.group(2) == "TERMINAL"
                else None,
            )
        )
    return tuple(sorted(rows, key=lambda r: r.at))


def _source_identity(
    match: re.Match[str], cells: dict[str, str], names: Sequence[str]
) -> tuple[str, ...]:
    """What makes two lines one delivery: the writer's req= (one req can write several rows), else the whole row."""
    req = cells.get("req")
    if req is None:
        return (match.group(1), match.group(2), match.group(3))
    owner = (cells.get("lane", ""), cells.get("ticket", ""), cells.get("tickets", ""))
    return (match.group(2), req, *owner, *names)


class _Binding(BaseModel):
    """Which CLAIM row each TERMINAL row ends, by place in the rows, and why each other one ends none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ends: dict[int, int]
    refused: dict[int, EnumClosingRefusal]
    named: int


def _lane_of(row: _Row) -> str:
    return row.cells.get("lane") or row.cells.get("from", "")


def bind_closing_rows(rows: Sequence[_Row], covers_from: datetime) -> _Binding:
    """One pass over the rows in order: each TERMINAL is decided against every earlier CLAIM of its lane."""
    starts: dict[str, list[ModelClaimStart]] = defaultdict(list)
    ends: dict[int, int] = {}
    refused: dict[int, EnumClosingRefusal] = {}
    named = 0
    for index, row in enumerate(rows):
        lane = _lane_of(row)
        if row.kind == "CLAIM" and row.tickets():
            starts[lane].append(
                ModelClaimStart(
                    row=index,
                    at=row.at,
                    tickets=frozenset(row.tickets()),
                    run=row.cells.get("run", ""),
                )
            )
        elif row.kind == "TERMINAL":
            facts = ModelClosingFacts(
                at=row.at,
                lane=lane,
                tickets=frozenset(row.tickets()),
                run=row.cells.get("run", ""),
                names=row.claim_names,
            )
            verdict = decide_closing_row(facts, starts[lane], covers_from)
            if isinstance(verdict, EnumClosingRefusal):
                refused[index] = verdict
                continue
            ends[index] = verdict.row
            named += bool(row.claim_names)
            starts[lane][starts[lane].index(verdict)] = verdict.model_copy(
                update={"closed": True}
            )
    return _Binding(ends=ends, refused=refused, named=named)


def short_history_days(
    rows: Sequence[_Row], since: datetime, now: datetime, floor: int
) -> tuple[date, ...]:
    """The whole UTC days after ``since``'s and before ``now``'s that hold fewer than ``floor`` rows.

    The ledger takes thousands of rows a day, so such a day was not read: a ticket first claimed on it would be read as
    first claimed later, and counted in the wrong group (OMN-28005).
    """
    held = Counter(row.at.astimezone(UTC).date() for row in rows)
    first = since.astimezone(UTC).date() + timedelta(days=1)
    whole = (now.astimezone(UTC).date() - first).days
    days = (first + timedelta(days=offset) for offset in range(whole))
    return tuple(day for day in days if held[day] < floor)


class _Ticket(BaseModel):
    """Everything the rows say about one ticket."""

    claims: list[tuple[datetime, str, str]] = []  # (at, lane, arm cell or "")
    claim_scripts: list[
        tuple[datetime, bool]
    ] = []  # (at, actor is a script or arm=none): not a regression signal
    lane_hours: float = 0.0
    open_lanes: int = 0
    rsd_checks: list[
        str
    ] = []  # the rsd-check= cells of the ticket's TERMINALs: what an rsd lane says its /rsd check returned
    rsd_marked: bool = False  # any row of the ticket carries an RSD cell
    open_spans: list[
        tuple[datetime, datetime]
    ] = []  # CLAIMs no TERMINAL closed: (claim, the lane's last row)
    none_unjustified: list[
        bool
    ] = []  # per arm=none CLAIM: its work-kind is not supported by the CLAIM's own cells
    accepted: list[datetime] = []
    refused: list[datetime] = []
    blocked: list[ModelBlockedOutcome] = []


def _hours(delta: timedelta) -> float:
    return delta.total_seconds() / 3600.0


def _number(ticket: str) -> int:
    return int(ticket.removeprefix("OMN-"))


def _prs_named(cell: str) -> tuple[_PrKey, ...]:
    """The pull requests a pr= cell names, as (repository without its owner, number)."""
    return tuple((repo, int(number)) for repo, number in _PR_RE.findall(cell))


class _Job(BaseModel):
    """One CLAIM, the TERMINAL that closed it and the hand-offs its lane sent."""

    lane: str
    ticket: str
    claimed_at: AwareDatetime
    claim: dict[str, str]
    ended_at: AwareDatetime | None = None
    end: dict[str, str] = {}
    handoffs: dict[_PrKey, datetime] = {}
    handed_off: bool = False  # a hand-off MSG, whether or not it names a pull request

    def version(self) -> str:
        return self.claim.get("rsd") or self.end.get("rsd", "")

    def named(self) -> tuple[_PrKey, ...]:
        cells = (self.claim.get("pr", ""), self.end.get("pr", ""))
        found = [key for cell in cells for key in _prs_named(cell)]
        return tuple(dict.fromkeys([*found, *self.handoffs]))


def _jobs(rows: Sequence[_Row], recipient: str, binding: _Binding) -> list[_Job]:
    """Every job of the rows in CLAIM order. A TERMINAL ends the job ``binding`` gives it, or none."""
    jobs: list[_Job] = []
    by_row: dict[int, _Job] = {}
    by_lane: dict[str, list[_Job]] = defaultdict(list)
    for index, row in enumerate(rows):
        lane = _lane_of(row)
        tickets = row.tickets()
        if row.kind == "CLAIM" and tickets:
            job = _Job(lane=lane, ticket=tickets[0], claimed_at=row.at, claim=row.cells)
            jobs.append(job)
            by_row[index] = job
            by_lane[lane].append(job)
        elif index in binding.ends:
            job = by_row[binding.ends[index]]
            job.ended_at, job.end = row.at, row.cells
        elif row.kind == "MSG" and row.cells.get("to") == recipient and by_lane[lane]:
            job = by_lane[lane][-1]
            job.handed_off = True
            for key in _prs_named(row.cells.get("pr", "")):
                job.handoffs.setdefault(key, row.at)
    return jobs


def _ready(job: _Job) -> dict[_PrKey, datetime]:
    """The pull requests a job handed over as ready, each with its hand-off instant.

    A version job is ready when its TERMINAL says rsd-check=READY; the control runs no check, so its hand-off is what counts.
    """
    if job.version() == "control":
        if not (job.handed_off or job.end.get("outcome") == "handed-off"):
            return {}
    elif not _READY_RE.match(job.end.get("rsd-check", "")):
        return {}
    ready = dict(job.handoffs)
    if job.ended_at is not None:
        for key in _prs_named(job.end.get("pr", "")):
            ready.setdefault(key, job.ended_at)
    return ready


def _ended_before_sending(rows: Sequence[_Row]) -> dict[tuple[str, str], str]:
    """The lines the check before sending ended with no job, as (lane, ticket) to the RSD version on the row."""
    return {
        (row.cells.get("lane", ""), tickets[0]): row.cells.get("rsd-version", "")
        for row in rows
        if row.kind == "STATUS"
        and row.cells.get("state") == _ALREADY_MET_STATE
        and (tickets := row.tickets())
    }


def _version_reports(
    jobs: Sequence[_Job],
    unsent: dict[tuple[str, str], str],
    request: ModelRsdArmOutcomesRequest,
    cfg: ModelRsdArmOutcomesConfig,
) -> tuple[ModelRsdVersionReport, ...]:
    """One report per RSD version. The standing and rollout tickets' jobs are in none, as in the arms."""
    excluded = {*cfg.standing_tickets, *cfg.rollout_tickets}
    mine = [j for j in jobs if j.version() in _VERSIONS and j.ticket not in excluded]
    source = request.pull_requests
    facts: dict[_PrKey, ModelPrFact] = {
        (p.repository.rsplit("/", 1)[-1], p.number): p
        for p in (source.pull_requests if source else ())
    }
    # one pull request counts once, for the version whose job first handed it over (ready) or first named it (merged)
    ready: dict[_PrKey, tuple[datetime, _Job]] = {}
    for job in mine:
        for key, at in _ready(job).items():
            if key not in ready or at < ready[key][0]:
                ready[key] = (at, job)
    owner: dict[_PrKey, str] = {}
    for job in mine:
        for key in job.named():
            owner.setdefault(key, job.version())
    window = timedelta(hours=cfg.version_return_window_hours)
    # a later job on the same pull request is a fix, whatever its version; a review job is not
    later: dict[_PrKey, list[_Job]] = defaultdict(list)
    for job in jobs:
        if job.claim.get("work-kind") != "review":
            for key in job.named():
                later[key].append(job)
    reports: list[ModelRsdVersionReport] = []
    for version in _VERSIONS:
        of_version = [j for j in mine if j.version() == version]
        handed = {k: v for k, v in ready.items() if v[1].version() == version}
        came_back = pending = reds_unread = 0
        for key, (at, job) in handed.items():
            fact = facts.get(key)
            reds = None if fact is None else fact.reds_after_handoff
            reds_unread += reds is None
            fixed = any(
                other is not job and at < other.claimed_at <= at + window
                for other in later[key]
            )
            # the red-after-hand-off fact carries no instant, so any red counts as a return
            if fixed or (reds or 0) > 0:
                came_back += 1
            elif at + window > request.now:
                pending += 1
        settled = len(handed) - pending
        minutes = sum(
            _hours(j.ended_at - j.claimed_at) * 60
            for j in of_version
            if j.ended_at is not None
        )
        no_change = [
            j for j in of_version if _NO_CHANGE_RE.match(j.end.get("rsd-check", ""))
        ]
        # an ended line sent no job, so it adds to the count and nothing to the minutes
        ended_lines = {
            key
            for key, of_line in unsent.items()
            if of_line == version and key[1] not in excluded
        } - {(j.lane, j.ticket) for j in no_change}
        found_minutes = sum(
            _hours(j.ended_at - j.claimed_at) * 60
            for j in no_change
            if j.ended_at is not None
        )
        handover = Counter(
            match[1]
            for j in of_version
            if (match := _HANDOVER_RE.match(j.end.get("rsd-handover", "")))
        )
        merged: int | None = None
        if source is not None:
            merged = 0
            for key, holder in owner.items():
                fact = facts.get(key)
                if holder == version and fact and fact.merged_at:
                    merged += fact.merged_at <= request.now
        share = came_back / settled if settled else None
        per_merged = minutes / merged if merged else None
        report = ModelRsdVersionReport(
            version=version,
            n_tickets=len({j.ticket for j in of_version}),
            n_jobs=len(of_version),
            open_jobs=sum(j.ended_at is None for j in of_version),
            ready_prs=len(handed),
            came_back=came_back,
            share=share,
            pending_window=pending,
            reds_unread=reds_unread,
            merged_prs=merged,
            job_minutes=minutes,
            minutes_per_merged_pr=per_merged,
            found_done=len(no_change) + len(ended_lines),
            found_done_job_minutes=found_minutes,
            handover_ready=handover["READY"],
            handover_not_ready=handover["NOT-READY"],
            handover_cannot_check=handover["CANNOT-CHECK"],
            line="",
        )
        reports.append(report.model_copy(update={"line": _version_line(report, cfg)}))
    return tuple(reports)


def _version_line(r: ModelRsdVersionReport, cfg: ModelRsdArmOutcomesConfig) -> str:
    share = _UNREAD if r.share is None else f"{r.share:.4f}"
    merged = _UNREAD if r.merged_prs is None else str(r.merged_prs)
    if r.minutes_per_merged_pr is not None:
        per_merged = f"{r.minutes_per_merged_pr:.1f}"
    else:
        per_merged = _UNREAD if r.merged_prs is None else "none-merged"
    return (
        f"rsd={r.version} tickets={r.n_tickets} jobs={r.n_jobs} open_jobs={r.open_jobs} | ready_prs={r.ready_prs} "
        f"came_back_{cfg.version_return_window_hours:g}h={r.came_back} share={share} pending_window={r.pending_window} "
        f"reds_unread={r.reds_unread} | merged_prs={merged} job_min={r.job_minutes:.1f} min_per_merged_pr={per_merged} "
        f"| found_done={r.found_done} found_done_job_min={r.found_done_job_minutes:.1f} "
        f"| handover_ready={r.handover_ready} handover_not_ready={r.handover_not_ready} "
        f"handover_cannot_check={r.handover_cannot_check}"
    )


def _version_verdict(
    reports: Sequence[ModelRsdVersionReport], cfg: ModelRsdArmOutcomesConfig
) -> tuple[EnumRsdVersionVerdict, str]:
    """Whether version 2 is kept, against 1.1. No verdict below the minimum ready pull requests of each, or over an unread source."""
    by_version = {r.version: r for r in reports}
    base, new = by_version[_BASE_VERSION], by_version[_NEW_VERSION]
    settled = [r.ready_prs - r.pending_window for r in (base, new)]
    verdict = EnumRsdVersionVerdict.NONE
    if (
        min(settled) >= cfg.version_min_ready_prs
        and base.share is not None
        and new.share is not None
        and base.minutes_per_merged_pr is not None
        and new.minutes_per_merged_pr is not None
    ):
        points = round((base.share - new.share) * 100, 6)
        ceiling = round(
            base.minutes_per_merged_pr * (1 + cfg.version_max_minutes_rise_share), 6
        )
        keep = (
            points >= cfg.version_min_share_drop_points
            and round(new.minutes_per_merged_pr, 6) <= ceiling
        )
        verdict = EnumRsdVersionVerdict.KEEP_2 if keep else EnumRsdVersionVerdict.DROP_2
    line = (
        f"rsd versions verdict | verdict={verdict.value} | settled ready pull requests {_BASE_VERSION}={settled[0]} "
        f"{_NEW_VERSION}={settled[1]} of {cfg.version_min_ready_prs} needed | version {_NEW_VERSION} is kept only if its share is at least "
        f"{cfg.version_min_share_drop_points:g} points lower than {_BASE_VERSION}'s and its minutes per merged pull request are no more "
        f"than {cfg.version_max_minutes_rise_share:.0%} higher"
    )
    return verdict, line


class HandlerRsdArmOutcomes:
    """The per-arm report: hand-offs, lane-hours, merges, reds, spend, reopens, blocked outcomes and the primary outcome."""

    def handle(self, request: ModelRsdArmOutcomesRequest) -> ModelRsdArmOutcomesResult:
        cfg = request.config
        # a report is as of its now: a later row is not read
        rows = tuple(r for r in parse_rows(request.rows.rows) if r.at <= request.now)
        binding = bind_closing_rows(rows, request.rows.covers_from)
        tickets = self._tickets(rows, binding, cfg)
        standing = {t for t in tickets if t in cfg.standing_tickets}
        # the rollout's own build work (the ticket of this comparison and its children) is in neither arm: its lanes were briefed by hand, before the assignment ran
        rollout = {t for t in tickets if t in cfg.rollout_tickets} - standing
        jobs = _jobs(rows, cfg.handoff_recipient, binding)
        # the January comparison judges one process: only jobs started before the intake end count, and a ticket any of whose such CLAIMs runs version 2 is in neither arm
        version2 = {
            j.ticket
            for j in jobs
            if j.claim.get("rsd") == _NEW_VERSION and j.claimed_at < cfg.intake_end
        }
        version2 -= standing | rollout
        groups, violations, history_excluded, notes = self._groups(
            tickets,
            standing | rollout | version2,
            cfg,
            request.rows.covers_from,
        )
        versions = _version_reports(jobs, _ended_before_sending(rows), request, cfg)
        verdict, verdict_line = _version_verdict(versions, cfg)
        prs = self._pr_index(request)
        arm_of = {name: arm for arm, names in groups.items() for name in names}
        reports = tuple(
            self._report(arm, groups.get(arm, []), tickets, prs, arm_of, request, cfg)
            for arm in _ARMS_IN_ORDER
        )
        by_arm = {r.arm: r for r in reports}
        comparison = self._comparison(
            by_arm[EnumRsdArm.RSD],
            by_arm[EnumRsdArm.CONTROL],
            notes,
            request,
            cfg,
        )
        covered = max(
            0.0,
            _hours(
                cfg.adoption_at
                - max(
                    request.rows.covers_from + timedelta(days=cfg.history_margin_days),
                    cfg.adoption_at - timedelta(days=cfg.baseline_days),
                )
            )
            / 24,
        )
        header = (
            f"rsd_arm_outcomes now {_stamp(request.now)} | rows read {_stamp(request.rows.read_at)} basis {request.rows.basis} "
            f"| baseline covers {covered:.1f} of {cfg.baseline_days} days before {_stamp(cfg.adoption_at)} | install recorded {_stamp(cfg.installed_at)}, tickets first claimed between the adoption and it {notes['before_install']} "
            f"| pull requests read {_stamp(request.pull_requests.read_at if request.pull_requests else None)} "
            f"covering from {_stamp(request.pull_requests.covers_from if request.pull_requests else None)} (a merge before it reads as not merged) "
            f"| intent to treat: tickets whose only lanes are arm=none {notes['none_only']}, rsd-number tickets with no rsd-check cell on a TERMINAL {notes['rsd_undelivered']}, control-number tickets whose rows carry an rsd cell {notes['control_contaminated']}, tickets with no arm cell {notes['unassigned']} "
            f"| standing tickets excluded {len(standing)}, rollout tickets excluded {len(rollout)}, version 2 tickets excluded {len(version2)} | tickets too near the rows' start to tell a first claim {history_excluded} | assignment violations {len(violations)}"
        )
        unmatched = tuple(
            ModelUnmatchedClosingRow(
                reason=reason, ref=f"{_stamp(rows[index].at)} row={rows[index].line}"
            )
            for index, reason in binding.refused.items()
        )
        totals = Counter(u.reason for u in unmatched)
        refusals = tuple(
            ModelClosingRefusalCount(reason=reason, count=totals[reason])
            for reason in EnumClosingRefusal
            if totals[reason]
        )
        closed_unnamed = len(binding.ends) - binding.named
        closing_line = (
            f"rsd closing rows | closed_by_name={binding.named} closed_unnamed={closed_unnamed} "
            f"unmatched={len(unmatched)} | "
            + " ".join(f"{c.reason.value}={c.count}" for c in refusals)
        ).rstrip(" |")
        return ModelRsdArmOutcomesResult(
            now=request.now,
            baseline_covered_days=round(covered, 3),
            assignment_violations=tuple(violations[:_LISTED_VIOLATIONS]),
            standing_excluded=len(standing),
            rollout_excluded=len(rollout),
            history_excluded=history_excluded,
            none_only=notes["none_only"],
            unassigned=notes["unassigned"],
            before_install=notes["before_install"],
            rsd_undelivered=notes["rsd_undelivered"],
            control_contaminated=notes["control_contaminated"],
            arms=reports,
            comparison=comparison,
            version2_excluded=len(version2),
            versions=versions,
            version_verdict=verdict,
            closed_by_name=binding.named,
            closed_unnamed=closed_unnamed,
            closing_refusals=refusals,
            unmatched_closing_rows=unmatched,
            lines=(
                header,
                *(r.line for r in reports),
                comparison.line,
                *(v.line for v in versions),
                verdict_line,
                closing_line,
                *(
                    f"rsd unmatched closing row | reason={u.reason.value} | {u.ref}"
                    for u in unmatched
                ),
            ),
        )

    # ------------------------------------------------------------------ the rows

    @staticmethod
    def _tickets(
        rows: Sequence[_Row], binding: _Binding, cfg: ModelRsdArmOutcomesConfig
    ) -> dict[str, _Ticket]:
        found: dict[str, _Ticket] = defaultdict(_Ticket)
        claim_ticket: dict[int, str] = {}
        closed: set[int] = set()
        last_row: dict[str, datetime] = {}
        late_claims: set[int] = set()
        late_lanes: set[str] = set()  # lanes whose newest CLAIM came after the intake
        for index, row in enumerate(rows):
            tickets = row.tickets()
            lane = row.cells.get("lane", "")
            if row.kind == "CLAIM" and tickets:
                if row.at >= cfg.intake_end:
                    late_claims.add(index)
                    late_lanes.add(_lane_of(row))
                else:
                    late_lanes.discard(_lane_of(row))
            if index in binding.ends:
                late = binding.ends[index] in late_claims
            else:
                late = _lane_of(row) in late_lanes
            if late:
                continue  # a job started after the intake joins no arm, no violation, no hours
            if tickets and any(c in row.cells for c in _RSD_CELLS):
                found[tickets[0]].rsd_marked = True
            if index in binding.refused:
                continue  # no hour, closure, check or block, and no sign that the lane still worked
            if lane:
                last_row[lane] = row.at
            if row.kind == "CLAIM" and tickets:
                ticket = found[tickets[0]]
                arm = row.cells.get("arm", "")
                ticket.claims.append((row.at, lane, arm))
                if arm == "none":
                    kind = row.cells.get("work-kind", "")
                    supported = kind == "open-ended" or (
                        kind in ("continuation", "review") and bool(row.cells.get("pr"))
                    )
                    ticket.none_unjustified.append(not supported)
                ticket.claim_scripts.append(
                    (
                        row.at,
                        row.cells.get("actor", "").startswith("script:")
                        or arm == "none",
                    )
                )
                claim_ticket[index] = tickets[0]
            elif index in binding.ends:
                claim = binding.ends[index]
                closed.add(claim)
                owner = claim_ticket[claim]
                if "rsd-check" in row.cells:
                    found[owner].rsd_checks.append(row.cells["rsd-check"])
                found[owner].lane_hours += max(0.0, _hours(row.at - rows[claim].at))
                if row.cells.get("outcome") == "blocked":
                    reading = row.cause or ModelClosingCause(
                        state=EnumClosingCauseState.CANNOT_TELL
                    )
                    unnamed = (
                        "ambiguous: cannot tell"
                        if reading.state is EnumClosingCauseState.AMBIGUOUS
                        else "cannot tell"
                    )
                    found[owner].blocked.append(
                        ModelBlockedOutcome(
                            ticket=owner,
                            lane=_lane_of(row),
                            missing_item=(reading.cause or unnamed)[:160],
                            cause_label=reading.label,
                            source_cell=reading.source_cell,
                            cause_state=reading.state,
                        )
                    )
            if (
                row.kind == "MSG"
                and row.cells.get("to") == cfg.handoff_recipient
                and tickets
            ):
                found[tickets[0]].accepted.append(row.at)
            elif tickets and (
                "refused-needs" in row.cells or _REFUSED_RE.search(row.text)
            ):
                found[tickets[0]].refused.append(row.at)
        for claim, owner in claim_ticket.items():
            if claim not in closed:
                found[owner].open_lanes += 1
                started_at = rows[claim].at
                found[owner].open_spans.append(
                    (started_at, last_row.get(_lane_of(rows[claim]), started_at))
                )
        return dict(found)

    @staticmethod
    def _groups(
        tickets: dict[str, _Ticket],
        standing: set[str],
        cfg: ModelRsdArmOutcomesConfig,
        covers_from: datetime,
    ) -> tuple[dict[EnumRsdArm, list[str]], list[str], int, dict[str, int]]:
        groups: dict[EnumRsdArm, list[str]] = defaultdict(list)
        violations: list[str] = []
        notes = {
            "none_only": 0,
            "rsd_undelivered": 0,
            "control_contaminated": 0,
            "unassigned": 0,
            "before_install": 0,
        }
        history_excluded = 0
        floor = cfg.adoption_at - timedelta(days=cfg.baseline_days)
        known_from = covers_from + timedelta(days=cfg.history_margin_days)
        for name in sorted(tickets, key=_number):
            if name in standing or not tickets[name].claims:
                continue
            first = min(c[0] for c in tickets[name].claims)
            if first < known_from:
                history_excluded += 1  # the rows start too near its first visible CLAIM to tell a first claim from a reclaim
                continue
            if first < cfg.adoption_at:
                if first >= floor:
                    groups[EnumRsdArm.BASELINE].append(name)
                continue
            if cfg.installed_at is None or first < cfg.installed_at:
                notes["before_install"] += (
                    1  # the arm-writing brief was not yet running where this ticket was claimed
                )
                continue
            seen = {c[2] for c in tickets[name].claims if c[2]}
            if not seen:
                notes["unassigned"] += 1
                violations.append(
                    f"{name}: claimed after the install with no arm= cell (counted in the arm its number picks)"
                )
            # Intent to treat: a ticket is in the arm its number picks, whatever its lanes declared, so no brief can move a ticket out of an arm.
            picked = "control" if _number(name) % cfg.holdout_modulus == 0 else "rsd"
            wrong = sorted(c for c in seen if c in ("rsd", "control") and c != picked)
            if wrong:
                violations.append(
                    f"{name}: arm={wrong[0]} but the ticket number picks arm={picked}"
                )
            if seen == {"none"}:
                notes["none_only"] += 1
                if any(tickets[name].none_unjustified):
                    violations.append(
                        f"{name}: arm=none whose work-kind its CLAIM does not support (continuation and review name a pr=, open-ended names itself)"
                    )
            if picked == "rsd" and not tickets[name].rsd_checks:
                notes["rsd_undelivered"] += 1
            if picked == "control" and tickets[name].rsd_marked:
                notes["control_contaminated"] += 1
                violations.append(
                    f"{name}: a control-number ticket whose rows carry an rsd-check or rsd-build cell"
                )
            groups[EnumRsdArm(picked)].append(name)
        return groups, violations, history_excluded, notes

    @staticmethod
    def _pr_index(request: ModelRsdArmOutcomesRequest) -> dict[str, list[ModelPrFact]]:
        index: dict[str, list[ModelPrFact]] = defaultdict(list)
        for pr in request.pull_requests.pull_requests if request.pull_requests else ():
            if pr.merged_at is not None and pr.merged_at > request.now:
                pr = pr.model_copy(
                    update={"merged_at": None}
                )  # merged after the report's now: not merged yet
            for ticket in pr.tickets:
                index[ticket].append(pr)
        return index

    # ------------------------------------------------------------------ one group

    def _report(
        self,
        arm: EnumRsdArm,
        names: Sequence[str],
        tickets: dict[str, _Ticket],
        prs: dict[str, list[ModelPrFact]],
        arm_of: dict[str, EnumRsdArm],
        request: ModelRsdArmOutcomesRequest,
        cfg: ModelRsdArmOutcomesConfig,
    ) -> ModelArmReport:
        window = timedelta(days=cfg.reopen_window_days)
        pr_read = request.pull_requests is not None
        reopen = (
            {
                f.ticket: f.reopened_at
                if f.reopened_at is not None and f.reopened_at <= request.now
                else None
                for f in request.reopens.tickets
            }
            if request.reopens
            else None
        )
        maturity = timedelta(days=cfg.maturity_days)
        accepted = refused = none = merged = mature = 0
        reds: int | None = 0 if pr_read else None
        hours_to_merge: list[float] = []
        lane_hours = lane_hours_mature = 0.0
        claims_mature = open_mature = 0
        open_lanes = reclaimed = reopened = clean = pending = unknown = 0
        blocked: list[ModelBlockedOutcome] = []
        for name in names:
            row = tickets[name]
            mine = prs.get(name, [])
            merges = [p.merged_at for p in mine if p.merged_at]
            # merged: some pull request naming the ticket merged and none is still open; the window and the time to merge start at the first merge,
            # so a corrective pull request later never resets them
            merged_at = (
                min(merges) if merges and all(p.merged_at for p in mine) else None
            )
            # an unclosed CLAIM counts its hours to the last row its lane wrote (the evidence that it worked), never past the report's now: a dead lane
            # that wrote nothing costs nothing, a corrective lane after the merge costs what it wrote, and no figure depends on when the report is run
            hours = row.lane_hours + sum(
                max(0.0, _hours(end - start)) for start, end in row.open_spans
            )
            lane_hours += hours
            first_claim = min(c[0] for c in row.claims)
            ripe = (
                first_claim + maturity <= request.now and first_claim < cfg.intake_end
            )
            mature += ripe
            lane_hours_mature += hours if ripe else 0.0
            claims_mature += len(row.claims) if ripe else 0
            open_mature += row.open_lanes if ripe else 0
            open_lanes += row.open_lanes
            blocked += row.blocked
            first_ok = min(row.accepted) if row.accepted else None
            first_bad = min(row.refused) if row.refused else None
            if first_ok is None and first_bad is None:
                none += 1
            elif first_bad is not None and (first_ok is None or first_bad < first_ok):
                refused += 1
            else:
                accepted += 1
            if reds is not None:
                known = [p.reds_after_handoff for p in mine]
                reds = (
                    None
                    if any(v is None for v in known)
                    else reds + sum(v for v in known if v is not None)
                )
            if merged_at is None:
                continue
            merged += 1
            first_claim = min(c[0] for c in row.claims)
            hours_to_merge.append(max(0.0, _hours(merged_at - first_claim)))
            settled = (
                max(merges) + window
            )  # no change for a whole window after the last merge: a companion merged late never hands in a short window
            reclaimed += sum(
                1
                for (at, skip) in row.claim_scripts
                if merged_at < at <= settled and not skip
            )
            greens = [p.required_green_at_merge for p in mine]
            reopened_at = reopen.get(name) if reopen is not None else None
            if (
                reopen is not None
                and name in reopen
                and reopened_at is not None
                and merged_at < reopened_at <= settled
            ):
                reopened += 1
            if not ripe:
                continue  # the primary outcome judges tickets old enough to have merged and run their reopen window
            if any(g is False for g in greens) or (
                reopened_at is not None and merged_at < reopened_at <= settled
            ):
                continue
            shared = any(
                arm_of.get(other, arm) is not arm for p in mine for other in p.tickets
            )  # one pull request naming tickets of both arms credits the same work to both
            spread = (
                max(merges) - merged_at > window
            )  # merges more than a window apart: the first one's window says nothing of the work finished last
            if (
                any(g is None for g in greens)
                or reopen is None
                or name not in reopen
                or shared
                or spread
            ):
                unknown += 1
                mature -= 1  # an unknown ticket leaves the cohort, with its hours, in both arms alike; the share of them is gated
                lane_hours_mature -= hours
                claims_mature -= len(row.claims)
                open_mature -= row.open_lanes
            elif settled > request.now:
                pending += 1
            else:
                clean += 1
        n = len(names)
        fractions = (
            clean / mature if mature else None,
            clean / lane_hours_mature if lane_hours_mature > 0 else None,
        )
        receipts = self._spend(names, request)
        report = ModelArmReport(
            arm=arm,
            n_tickets=n,
            n_mature=mature,
            claims_mature=claims_mature,
            open_lanes_mature=open_mature,
            lane_hours_mature=round(lane_hours_mature, 2),
            handoff_first_accepted=accepted,
            handoff_first_refused=refused,
            no_handoff=none,
            merged=merged if pr_read else None,
            not_merged=n - merged if pr_read else None,
            reds_after_handoff=reds,
            median_claim_to_merge_hours=round(statistics.median(hours_to_merge), 2)
            if hours_to_merge and pr_read
            else None,
            lane_hours=round(lane_hours, 2),
            open_lanes=open_lanes,
            tokens_in=receipts[0],
            tokens_out=receipts[1],
            cost_usd=receipts[2],
            reopened_within_window=reopened if reopen is not None else None,
            reclaimed_within_window=reclaimed,
            blocked_count=len(blocked),
            blocked=tuple(blocked[: cfg.blocked_listed]),
            clean=clean,
            clean_pending_window=pending,
            clean_unknown=unknown,
            clean_fraction=None if fractions[0] is None else round(fractions[0], 4),
            clean_per_lane_hour=None
            if fractions[1] is None
            else round(fractions[1], 4),
            line="",
        )
        return report.model_copy(update={"line": self._line(report, request, cfg)})

    @staticmethod
    def _spend(
        names: Sequence[str], request: ModelRsdArmOutcomesRequest
    ) -> tuple[int | None, int | None, float | None]:
        if request.receipts is None:
            return None, None, None
        wanted = set(names)
        mine = [r for r in request.receipts.receipts if r.ticket in wanted]
        tokens_in = (
            None
            if any(r.tokens_in is None for r in mine)
            else sum(r.tokens_in or 0 for r in mine)
        )
        tokens_out = (
            None
            if any(r.tokens_out is None for r in mine)
            else sum(r.tokens_out or 0 for r in mine)
        )
        cost = (
            None
            if any(r.cost_usd is None for r in mine)
            else round(sum(r.cost_usd or 0.0 for r in mine), 4)
        )
        return tokens_in, tokens_out, cost

    @staticmethod
    def _line(
        r: ModelArmReport,
        request: ModelRsdArmOutcomesRequest,
        cfg: ModelRsdArmOutcomesConfig,
    ) -> str:
        def show(value: object) -> str:
            return _UNREAD if value is None else str(value)

        days = cfg.reopen_window_days
        return (
            f"arm={r.arm.value} n={r.n_tickets} | first hand-off accepted={r.handoff_first_accepted} refused={r.handoff_first_refused} "
            f"none={r.no_handoff} | merged={show(r.merged)}/{r.n_tickets} reds_after_handoff={show(r.reds_after_handoff)} "
            f"median_claim_to_merge_h={show(r.median_claim_to_merge_hours)} | lane_hours={r.lane_hours} open_lanes={r.open_lanes} "
            f"| tokens_in={show(r.tokens_in)} tokens_out={show(r.tokens_out)} cost_usd={show(r.cost_usd)} "
            f"| reopened_{days}d={show(r.reopened_within_window)} reclaimed_{days}d={r.reclaimed_within_window} "
            f"| blocked={r.blocked_count} | mature(>={cfg.maturity_days}d)={r.n_mature}/{r.n_tickets} lane_hours_mature={r.lane_hours_mature} "
            f"clean={r.clean}/{r.n_mature} pending_window={r.clean_pending_window} unknown={r.clean_unknown} "
            f"clean_fraction={show(r.clean_fraction)} clean_per_lane_hour={show(r.clean_per_lane_hour)} "
            f"| read pr {_stamp(request.pull_requests.read_at if request.pull_requests else None)} "
            f"receipts {_stamp(request.receipts.read_at if request.receipts else None)} "
            f"reopens {_stamp(request.reopens.read_at if request.reopens else None)}"
        )

    # ------------------------------------------------------------------ the comparison

    @staticmethod
    def _comparison(
        rsd: ModelArmReport,
        control: ModelArmReport,
        notes: dict[str, int],
        request: ModelRsdArmOutcomesRequest,
        cfg: ModelRsdArmOutcomesConfig,
    ) -> ModelComparison:
        after = rsd.n_tickets + control.n_tickets
        unassigned_share = notes["unassigned"] / after if after else 0.0
        contaminated = (
            notes["control_contaminated"] / control.n_tickets
            if control.n_tickets
            else 0.0
        )
        undelivered = notes["rsd_undelivered"] / rsd.n_tickets if rsd.n_tickets else 0.0
        # each gate reads the worse arm: a pooled share could let one arm lose most of its tickets or lanes unnoticed
        unknown_share = max(
            r.clean_unknown / (r.n_mature + r.clean_unknown)
            if r.n_mature + r.clean_unknown
            else 0.0
            for r in (rsd, control)
        )
        open_share = max(
            r.open_lanes_mature / r.claims_mature if r.claims_mature else 0.0
            for r in (rsd, control)
        )
        if request.pull_requests is None or request.reopens is None:
            state = EnumComparisonState.UNREAD
        elif cfg.installed_at is None:
            state = EnumComparisonState.NOT_INSTALLED
        elif request.now < cfg.reading_at:
            state = EnumComparisonState.BEFORE_READING
        elif (
            request.rows.covers_from + timedelta(days=cfg.history_margin_days)
            > cfg.installed_at
        ):
            state = (
                EnumComparisonState.ROWS_TOO_SHORT
            )  # tickets claimed just after the install could not be told from reclaims
        elif contaminated > cfg.max_control_contaminated_share:
            state = EnumComparisonState.CONTROL_CONTAMINATED
        elif undelivered > cfg.max_rsd_undelivered_share:
            state = EnumComparisonState.TREATMENT_UNDELIVERED
        elif any(
            abs((s.read_at - request.now).total_seconds())
            > cfg.source_skew_hours * 3600
            for s in (request.pull_requests, request.reopens)
        ):
            state = (
                EnumComparisonState.SOURCE_NOT_AS_OF
            )  # a pull request's open or closed state is known only as of its read
        elif unknown_share > cfg.max_unknown_share:
            state = EnumComparisonState.UNKNOWN_FACTS
        elif open_share > cfg.max_open_lane_share:
            state = EnumComparisonState.OPEN_LANES
        elif min(rsd.lane_hours_mature, control.lane_hours_mature) <= 0:
            state = EnumComparisonState.NO_LANE_HOURS
        elif unassigned_share > cfg.max_unassigned_share:
            state = EnumComparisonState.UNASSIGNED_SHARE
        elif min(rsd.n_mature, control.n_mature) < cfg.min_tickets_per_arm:
            state = EnumComparisonState.INSUFFICIENT_N
        else:
            state = EnumComparisonState.REPORTABLE
        difference = (
            None
            if rsd.clean_per_lane_hour is None or control.clean_per_lane_hour is None
            else round(rsd.clean_per_lane_hour - control.clean_per_lane_hour, 4)
        )
        shown = _UNREAD if difference is None else str(difference)
        no_verdict = state is not EnumComparisonState.REPORTABLE
        line = (
            f"primary outcome ({PRIMARY_OUTCOME}) | state={state.value} (minimum {cfg.min_tickets_per_arm} mature tickets per arm, "
            f"unknown facts {rsd.clean_unknown + control.clean_unknown} ({unknown_share:.2f} of {cfg.max_unknown_share:.2f} allowed), open lanes {open_share:.2f} of {cfg.max_open_lane_share:.2f}, unassigned share {unassigned_share:.2f} of {cfg.max_unassigned_share:.2f} allowed, control contamination {contaminated:.2f} of {cfg.max_control_contaminated_share:.2f}, rsd undelivered {undelivered:.2f} of {cfg.max_rsd_undelivered_share:.2f}, reading at {_stamp(cfg.reading_at)}, a ticket still inside its reopen window at the reading counts as not clean ({rsd.clean_pending_window + control.clean_pending_window}); "
            f"{'no verdict stated' if no_verdict else 'counts only, no causal claim'}) "
            f"| rsd assigned={rsd.n_tickets} mature n={rsd.n_mature} clean={rsd.clean} lane_hours_mature={rsd.lane_hours_mature} "
            f"| control assigned={control.n_tickets} mature n={control.n_mature} clean={control.clean} "
            f"lane_hours_mature={control.lane_hours_mature} | difference_per_lane_hour={shown}"
        )
        return ModelComparison(
            state=state,
            primary_outcome=PRIMARY_OUTCOME,
            min_tickets_per_arm=cfg.min_tickets_per_arm,
            rsd_n=rsd.n_mature,
            control_n=control.n_mature,
            rsd_clean=rsd.clean,
            control_clean=control.clean,
            rsd_lane_hours=rsd.lane_hours_mature,
            control_lane_hours=control.lane_hours_mature,
            difference_per_lane_hour=difference,
            line=line,
        )
