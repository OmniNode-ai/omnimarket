# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who gets the places of one lane queue plan, and why a line got none (OMN-26962)."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from omnimarket.models.lane_settlement import ModelOpenClaim
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    _PR,
    MERGED_REASON_PREFIX,
    named_prs,
    second_lane_prs,
    unfenced,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ALREADY_MET_REASON_PREFIX,
    COLUMNS,
    NO_TICKET,
    LaneQueueError,
    ModelLaneQueueLine,
    _age,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_places import (
    ProtocolHoldingLine,
    ProtocolQueueRows,
)

#: The row's reason of a line a plan did not lease because another lane or line holds its ticket or pull request.
HELD_TICKET = "not taken: another lane or line holds its ticket"
HELD_PR = "not taken: a live lane or line holds its pull request"


def held_reason(by_pr: bool, holder: str) -> str:
    """The reason of a line held for its ticket or pull request, naming the lane that holds it when one is known."""
    reason = HELD_PR if by_pr else HELD_TICKET
    return f"{reason}: held by {holder}" if holder else reason


_FULL_HEAD = re.compile(r"[0-9a-f]{40}", re.IGNORECASE)
_VERDICT_CELL = re.compile(r"(?:not-)?(?:accept|refus)", re.IGNORECASE)
_CELL = re.compile(r"[A-Za-z][A-Za-z0-9_-]*=")
#: The reading itself did not happen or did not end; other work left undone does not count.
_NOT_READ_SAID = (
    r"\bread(?:er|ing)?\b\s*(?:is\s+|was\s+|:\s*)?(?:(?:not|never|could\s+not\s+be|cannot\s+be)\s+(?:yet\s+)?"
    r"(?:done|finished|ended|given|completed|made|run|taken)\b"
    r"|no\s+(?:free\s+|test\s+)?(?:place|slot)\b)"
)
_UNREAD = re.compile(_NOT_READ_SAID, re.IGNORECASE)
#: As above, and a reading that is still to come.
_NOT_READ = re.compile(
    _NOT_READ_SAID
    + r"|\bwants a second read|\b(?:reader|reading)\s+(?:is\s+)?(?:still\s+)?owed\b",
    re.IGNORECASE,
)
#: A writer's own refusal (a hook or a gate turned its work away) judges no change.
_WRITERS_REFUSAL = re.compile(
    r"refuse[ds]?\b.*\b(?:commit hook|my (?:repair|push|commit|fix|change|edit))\b",
    re.IGNORECASE,
)
_CRITERIA = r"ac\d+(?:(?:\s*,\s*|\s+and\s+|\s+to\s+)ac\d+)*"
#: A verdict as readers write it, at the start of the row's words.
_READING_RESULT = re.compile(
    r"(?:done(?:, waits for the ready list)?\s*[:.;,]\s*)?(?:"
    r"(?:accept(?:ed|s)?|refuse[ds]?)\b"
    r"|(?:(?:change|content|draft) )?accepted at (?:this|that|the) head\b"
    rf"|(?:{_CRITERIA}\s+)?(?:second[- ]lane\s+|second\s+)?"
    r"(?:read(?:ing|er)?|verdict|reader verdict)\b[^.;|]{0,80}?"
    r"\b(?:accept(?:s|ed)?|refus(?:e|es|ed|al)|proven|pass(?:ed)?)\b"
    rf"|{_CRITERIA}\s+(?:accepted|refused|accept|acceptance (?:recorded|stands))\b"
    r"|ready-for-mark sent\b)",
    re.IGNORECASE,
)
_REVIEW_KIND = re.compile(r"(?im)^[ \t]*Lane kind:[ \t]*review-readiness[ \t]*$")
#: A reader line may name the head short; it then has to match one read head only.
_REVIEW_HEAD = re.compile(
    r"\bhead(?:[ \t]*[=:][ \t]*|[ \t]+)([0-9a-f]{7,40})\b", re.IGNORECASE
)


class HandlerQueuePlaces:
    """Group the ranked leases without letting a reservation compete with a higher rank on its host."""

    held_ticket = HELD_TICKET
    held_pr = HELD_PR

    @staticmethod
    def finished_reading(cells: Mapping[str, str], raw: str) -> tuple[str, str] | None:
        """The change and full head a TERMINAL says were read, independent of the lane name."""
        if cells.get("outcome") != "done":
            return None
        pr = cells.get("pr", "").removeprefix("OmniNode-ai/")
        head = cells.get("head", "")
        if not _PR.fullmatch(pr) or not _FULL_HEAD.fullmatch(head):
            return None
        key = pr.lower(), head.lower()
        if _VERDICT_CELL.match(cells.get("verdict", "")):
            return key
        if _NOT_READ.search(raw):
            return None
        said = (part for part in raw.split(" | ") if not _CELL.match(part))
        # Only a verdict finishes a reading: the words done or ended alone, or the lane's kind, say nothing of one.
        if any(
            _READING_RESULT.match(part) and not _WRITERS_REFUSAL.match(part)
            for part in said
        ):
            return key
        return None

    def unread_end(self, cells: Mapping[str, str], raw: str) -> bool:
        """Whether a lane ended done while its own words say the reading did not happen."""
        return (
            cells.get("outcome") == "done"
            and not _VERDICT_CELL.match(cells.get("verdict", ""))
            and _UNREAD.search(raw) is not None
        )

    def is_reading_line(self, document: str, end_mark: str) -> bool:
        """Whether a stored line's current brief asks for a reading of one change at one head."""
        return self._line_reading(document, end_mark) is not None

    def _line_reading(self, document: str, end_mark: str) -> tuple[str, str] | None:
        """The change and head of the current brief, excluding a previous attempt's quoted history."""
        cells = document.split("\t")
        if len(cells) not in (len(COLUMNS) - 1, len(COLUMNS)):
            return None
        brief = cells[5].replace("\\n", "\n").partition("\n\n" + end_mark)[0]
        return self.reading_key(cells[4], brief)

    @staticmethod
    def reading_key(pr: str, brief: str) -> tuple[str, str] | None:
        """Only a reader with one unambiguous change and head may finish without a lease."""
        clean = "\n".join(
            line
            for line in unfenced(brief).splitlines()
            if not line.lstrip().startswith(">")
        )
        second = second_lane_prs(clean)
        if not second and not _REVIEW_KIND.search(clean):
            return None
        prs = set(second).union(named_prs(pr, clean))
        heads = {head.lower() for head in _REVIEW_HEAD.findall(clean)}
        if len(prs) != 1 or not heads:
            return None
        head = max(heads, key=len)
        if not all(head.startswith(other) for other in heads):
            return None
        return prs.pop().lower(), head

    def finished_reading_reason(
        self, document: str, finished: Collection[tuple[str, str]], end_mark: str
    ) -> str | None:
        """The reason a line ends without a start, when its reading has already finished."""
        if not finished:
            return None
        key = self._line_reading(document, end_mark)
        if key is None:
            return None
        pr_named, head = key
        read = {
            full
            for name, full in finished
            if name == pr_named and full.startswith(head)
        }
        if len(read) != 1:
            return None
        return f"reading-finished: {pr_named} at {read.pop()}"

    @staticmethod
    def _in_flight(
        row: Mapping[str, Any],
        placer: str,
        now: datetime,
        *,
        claimed: bool,
        settle: timedelta,
        grace: timedelta,
        done: str,
        leased: str,
        refused: str,
    ) -> bool:
        """Whether another pass holds this line, or it was sent and its lane may still be on its way to a CLAIM."""
        state = row.get("state")
        if state == done:
            placed = _age(dict(row), "placed_at", now)
            return (
                not claimed
                and placed is not None
                and placed <= grace
                and not str(row.get("reason", "")).startswith(
                    (MERGED_REASON_PREFIX, ALREADY_MET_REASON_PREFIX)
                )
            )
        if state == refused:
            return False
        started = _age(dict(row), "started_at", now)
        if started is not None and started < settle:
            return True
        until = row.get("expires_at")
        return (
            state == leased
            and row.get("holder") != placer
            and bool(until)
            and datetime.fromisoformat(str(until)) > now
        )

    def lines_in_flight(
        self,
        read_line: Callable[[str], ModelLaneQueueLine],
        rows: Mapping[str, Mapping[str, Any]],
        placer: str,
        claimed: Collection[str],
        now: datetime,
        *,
        settle: timedelta,
        grace: timedelta,
        done: str,
        leased: str,
        refused: str,
    ) -> list[ModelLaneQueueLine]:
        """The lines in flight: a second line of their ticket, or a second lane of their pull request, is never sent beside
        them."""
        lines: list[ModelLaneQueueLine] = []
        for lane, row in rows.items():
            if not self._in_flight(
                row,
                placer,
                now,
                claimed=lane in claimed,
                done=done,
                leased=leased,
                refused=refused,
                settle=settle,
                grace=grace,
            ):
                continue
            with contextlib.suppress(LaneQueueError):
                lines.append(read_line(lane))
        return lines

    def running_holders(
        self, claims: Iterable[ModelOpenClaim], running: Collection[str]
    ) -> dict[str, str]:
        """Each ticket and each pull request (``<repo>#<n>``) a running remote lane's CLAIM names, with that lane.

        The pull requests are read from the CLAIM rows' ``pr=`` cells. Two lanes on one key name the first by name.
        """
        held: dict[str, str] = {}
        for claim in sorted(claims, key=lambda each: each.lane):
            if claim.lane not in running:
                continue
            tickets = (part.strip() for part in claim.ticket.split(","))
            prs = (part.strip() for part in claim.pr.split(","))
            for key in (
                *(t for t in tickets if t not in ("", NO_TICKET) and "#" not in t),
                *(pr.rpartition("/")[2] for pr in prs if "#" in pr),
            ):
                held.setdefault(key, claim.lane)
        return held

    def owners(
        self,
        busy: Iterable[str],
        holders: Mapping[str, str] | None,
        holding: Iterable[ProtocolHoldingLine],
    ) -> dict[str, list[str]]:
        """The tickets and pull requests that are held, each with the lanes that hold it.

        ``busy`` are those the running lanes hold, named by ``holders``; ``holding`` are the lines in flight, each
        holding its ticket and the pull requests it names. A busy key with no holder given stays held and names none.
        """
        named = holders or {}
        owners = {
            key: [named[key]] if key in named else []
            for key in busy
            if key not in ("", NO_TICKET)
        }
        for line in holding:
            keys = (line.ticket, *named_prs(line.pr, line.brief))
            self.take(owners, line.lane, keys)
        return owners

    def take(
        self, owners: dict[str, list[str]], lane: str, keys: Iterable[str]
    ) -> None:
        """``lane`` holds ``keys`` from here on."""
        for key in keys:
            if key not in ("", NO_TICKET):
                owners.setdefault(key, []).append(lane)

    def holder(
        self, owners: Mapping[str, list[str]], lane: str, keys: Iterable[str]
    ) -> str:
        """The first lane other than ``lane`` that holds one of ``keys``; "" when none is known."""
        return next(
            (o for key in sorted(keys) for o in owners.get(key, ()) if o != lane), ""
        )

    def handle(self, request: ModelQueuePlacesRequest) -> ModelQueuePlaces:
        take = tuple(lane for lane in request.waiting if lane in request.hosts)
        marked = tuple(lane for lane, rank in request.waiting.items() if rank == 0)
        p0_taken = tuple(lane for lane in marked if lane in request.hosts)
        p0_hosts = {request.hosts[lane] for lane in p0_taken}
        places = request.places or 0
        groups: dict[int | None, list[str]] = {}
        for lane in take:
            rank, host = request.waiting[lane], request.hosts[lane]
            # Only the oldest ordinary lines immediately following P0 may share its group.
            # A pool placement can use either pin, so both hosts must be distinct and pinned.
            if (
                rank is None
                and places
                and groups.keys() == {0}
                and request.pool_host not in p0_hosts
                and host != request.pool_host
                and host not in p0_hosts
            ):
                groups[0].append(lane)
                places -= 1
            else:
                groups.setdefault(rank, []).append(lane)
        return ModelQueuePlaces(
            take=take,
            marked=marked,
            p0_taken=p0_taken,
            groups=tuple(tuple(group) for group in groups.values()),
        )

    def admit(
        self,
        queue: ProtocolQueueRows,
        placer: str,
        lane: str,
        row: Mapping[str, Any],
        *,
        resumed: bool,
        busy: bool,
        by_pr: bool,
        full_reason: str,
        holder: str = "",
    ) -> bool:
        """Keep or take an eligible lease. Yield an unstarted reservation if it lost its turn."""
        if not busy and not full_reason:
            return resumed or queue.lease(lane, placer)
        reason = held_reason(by_pr, holder) if busy else full_reason
        if resumed:
            queue.release(lane, placer, reason, counted=False, unstarted_only=True)
        else:
            # Clear an expired hold even when the run is full. Do not rewrite an unchanged row.
            previous = row.get("reason", "")
            if not busy:
                if not str(previous).startswith((HELD_PR, HELD_TICKET)):
                    return False
                reason = ""
            if previous != reason and queue.lease(lane, placer):
                queue.release(lane, placer, reason, counted=False)
        return False

    def not_taken(
        self,
        queue: ProtocolQueueRows,
        lane: str,
        *,
        refused: str,
        unsettled: Collection[str],
        held_draft: Collection[str],
        full: bool,
        room: int,
        now: datetime,
        owners: Mapping[str, list[str]] | None = None,
    ) -> str:
        """Why a plan did not lease a P0 line, read from the line's row as the plan left it."""
        row = queue.row(lane) or {}
        said = str(row.get("reason", ""))
        if row.get("state") == refused:
            return said
        if lane in held_draft:
            return (
                "not taken: the change it repairs is a draft, waits for the ready list"
            )
        if lane in unsettled:
            return "not taken: a send of it was started and has not settled"
        until = row.get("expires_at") or row.get("not_before")
        if until and datetime.fromisoformat(str(until)) > now:
            return said or f"not taken: another run holds its lease until {until}"
        document = queue.document(lane) or ""
        # A lane line writes its line breaks as a literal ``\\n`` between tab cells; its second cell is the ticket.
        second = second_lane_prs(document.replace("\\n", "\n").replace("\t", "\n"))
        keys = second or document.split("\t")[1:2]
        # A line another lane holds says so, and names it, whether or not the run also filled.
        if holder := self.holder(owners or {}, lane, keys):
            return held_reason(bool(second), holder)
        if full:
            return f"not taken: no room left (room {room})"
        return f"{HELD_PR if second else HELD_TICKET}, or took its lease"

    def with_limits(
        self, config: Mapping[str, Any], limits: ModelLaneQueueLimits
    ) -> dict[str, Any]:
        """``config`` with the stored limits: the plan's and launch's in its bounds, the fill-tick's beside them."""
        return {
            **config,
            "bounds": {
                **config["bounds"],
                **limits.model_dump(
                    include={"max_parallel", "ordinary_places"}, exclude_none=True
                ),
            },
            "lane_bounds": limits.model_dump(
                include={"min_lanes", "max_lanes", "queue_low_seconds"}
            ),
        }


__all__ = ["HELD_PR", "HELD_TICKET", "HandlerQueuePlaces"]
