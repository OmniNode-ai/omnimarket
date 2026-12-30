# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one placement's answer means for its queue line (OMN-26962): placed, put back (repaired, or later), or refused by name.

The rules are the ones the session fill learned one refusal at a time. A refusal that names its own fix in the brief (an
acknowledgement, a cited or continued pull request) gets that fix and goes back at once; a line that was refused for
something that passes (a newer ledger row, a ticket another lane holds) goes back later; any other refusal ends the line
with the runner's own words, so a line is never dropped without its reason.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict

EXIT_PLACED = 0
EXIT_REFUSED = 3
EXIT_DUPLICATE_LANE = 74
EXIT_NO_HOST = 75
EXIT_UNSTARTED = 76
# The host lane guard's own line for a start its cap refused, or whose cap it could not read: the host's state, not the line's.
_HOST_CAP = re.compile(
    r'LANE-GUARD-REFUSED \{[^\n]*"code": "host_lane_cap(?:_unread)?"'
)
NO_HOST = "no-host"
# The runner's words for a fault of the host it runs on (a tool or a login it needs is missing): no line can place until it is fixed.
HOST_FAULT = "prerequisite-unavailable"
# The same status and prefix carry the runner's refusals of a line's own brief; no retry and no other host fixes those.
LINE_OWN_REFUSALS = (
    "REMOTE-LANE-INPUT-MISSING",
    "conflicting host prerequisites",
    "Required host must name",
    "Host-local inputs",
)
# The runner's status for a change the landing controller keeps out (OMN-27135): the answer does not change on a retry, so the line ends refused with the runner's words.
CONTROLLER_KEEPS_OUT = "status=controller-keeps-out"
HELD_TICKET_DELAY_SECONDS = 1800
RETRY_DELAY_SECONDS = 300
REASON_CHARS = 400

_RUNNER_CAUSE = re.compile(
    r"REMOTE-LANE-[A-Z-]+|status=[\w-]+ exit=\d+|cannot resolve |cannot read the default branch"
)
_ACK = re.compile(r"ticket-state-ack=(OMN-\d+):(\w+)`?(?: after read|`)")
_ACK_STALE = re.compile(
    r"ticket-state-ack=(OMN-\d+):(\w+) is stale(?:: (OMN-\d+ reads .+? in Linear))?"
)
# The line's own memory of the acks refused as stale. It must not read as an ack to the runner, so it is not spelled
# ``ticket-state-ack=``.
_STALE_MEMORY = re.compile(r"^stale-ack-refused=(OMN-\d+):(\w+)(?: \((.*)\))?$", re.M)
_MERGED = re.compile(r"(OMN-\d+) has a merged implementation")
_CITES = re.compile(
    r"cites-pr=([\w.-]+#\d+): name it"
    r"|names (?:an )?open (?:draft )?pull request ([\w.-]+#\d+)"
)
# A title may hold parentheses two deep; a plain ``[^)]*`` would stop inside it.
_TITLE = r"\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
_COVERED = re.compile(
    rf"open (?:draft )?pull request ([\w.-]+#\d+) {_TITLE} already covers this change by ticket"
)
_SITE_OVERLAP = re.compile(
    rf"open (?:draft )?pull request ([\w.-]+#\d+) {_TITLE} already changes this brief's declared site"
)
# A resend refusal whose newest TERMINAL is blocked for a reason that is not a repository bar (a bar reads ``blocked on host``).
_RESEND = re.compile(
    r"REFUSED-RESEND (OMN-\d+): newest TERMINAL of (\S+) is blocked \(not a repo bar\) \d+m ago: (.*?); answer that blocker"
)
_RETIRED_HEAD = re.compile(
    r"([\w.-]+#\d+) is at head [0-9a-f]+ where its newest TERMINAL .{0,80}outcome=blocked"
)


#: A line not sent because its ticket's newest TERMINAL is blocked, and one kept back because that could not be read.
RESEND_REFUSED = "refused-resend"
RESEND_HELD = "held-resend-unread"
BLOCKER_CHARS = 200
# The line's own words that it answers a lane's block, or is another task than the one that lane was blocked on.
_ANSWERS_BLOCK = re.compile(
    r"(?<![\w-])(?:addresses-block|different-task-from)=([\w.-]+(?:,[\w.-]+)*)"
)


class ModelResendRuling(BaseModel):
    """Why queue-place does not send a line: the outcome its pass output names, and the reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: Literal["refused-resend", "held-resend-unread"]
    reason: str


def _repo_name(cell: str) -> str:
    """``OmniNode-ai/omnimarket``, ``omnimarket#12`` and ``omnimarket`` all name ``omnimarket``."""
    return cell.strip().partition("#")[0].rpartition("/")[2].lower()


def judge_resend(
    brief: str,
    ticket: str,
    repo: str,
    host: str,
    pool_host: str,
    terminal: Mapping[str, str],
) -> ModelResendRuling | None:
    """Refuses a line whose ticket's newest TERMINAL (its ledger cells) is blocked for the line's repository and host.

    A TERMINAL that names no repository or no host is not shown to be about another one, so it counts; so does any host
    beside the pool, which may place the line anywhere. A line naming that lane in ``addresses-block`` or
    ``different-task-from`` is sent.
    """
    if terminal.get("outcome", "").lower() != "blocked":
        return None
    lane = terminal.get("lane", "")
    if lane in {
        n.rstrip(".") for m in _ANSWERS_BLOCK.findall(brief) for n in m.split(",")
    }:
        return None
    if (
        blocked_repo := _repo_name(terminal.get("repo") or terminal.get("pr", ""))
    ) and blocked_repo != _repo_name(repo):
        return None
    if (
        (blocked_host := terminal.get("host", ""))
        and host != pool_host
        and blocked_host not in (host, pool_host)
    ):
        return None
    blocker = " ".join(terminal.get("blocker", "").replace("|", "/").split())
    return ModelResendRuling(
        outcome="refused-resend",
        reason=f"REFUSED-RESEND {ticket}: newest TERMINAL of {lane} is blocked"
        + (f": {blocker[:BLOCKER_CHARS]}" if blocker else "")
        + f"; answer it with addresses-block={lane}, or name different-task-from={lane}",
    )


class ModelPlacementVerdict(BaseModel):
    """What the queue does with the line: ``placed``, ``release`` (with the repaired cells) or ``refuse``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: Literal["placed", "release", "refuse"]
    reason: str
    brief: str
    pr: str
    delay_seconds: int = 0
    counted: bool = True
    #: The cause is the lab's, not the line's: enough of these in a row stop the run.
    stops_run: bool = False


def refusal_text(output: str) -> str:
    """The runner's own refusal: every REFUSED line, else its cause lines and its last line.

    A ``NOT-PLACED`` last line says only that the runner did not start the lane; the cause (``pr-head-unreadable``,
    ``repo-unresolved``) is on the runner's lines before it, so those ride in front of it instead of being dropped.
    """
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if refused := [line for line in lines if "REFUSED" in line]:
        return " ".join(refused)
    last = lines[-1:]
    if last and last[0].startswith("NOT-PLACED"):
        return " ".join(
            [*[line for line in lines[:-1] if _RUNNER_CAUSE.search(line)], *last]
        )
    return " ".join(last)


def _asked(refusal: str) -> list[tuple[str, str]]:
    """The acks the refusal asks the brief to carry."""
    return list(
        dict.fromkeys(
            _ACK.findall(refusal)
            + [(ticket, "merged") for ticket in _MERGED.findall(refusal)]
        )
    )


def _remembered(brief: str) -> dict[tuple[str, str], str]:
    """The acks this line had refused as stale, each with what the runner read."""
    return {(t, s): reading for t, s, reading in _STALE_MEMORY.findall(brief)}


def _refused_both_ways(brief: str, refusal: str) -> str:
    """Names each ack the refusal asks for that the line has had refused as stale; empty when there is none."""
    remembered = _remembered(brief) | {
        (t, s): read for t, s, read in _ACK_STALE.findall(refusal)
    }
    return "".join(
        f"refused both ways: ticket-state-ack={ticket}:{state} was stale"
        f"{f' ({reading})' if (reading := remembered[ticket, state]) else ''}"
        " and is asked for again: "
        for ticket, state in _asked(refusal)
        if (ticket, state) in remembered
    )


def repaired(brief: str, pr: str, refusal: str) -> tuple[str, str]:
    """The brief and pull request cell with every fix the refusal names applied (unchanged when it names none)."""
    stale = _ACK_STALE.findall(refusal)
    for ticket, state, reading in stale:
        brief = re.sub(rf" ?ticket-state-ack={re.escape(ticket)}:\w+", "", brief)
        if (ticket, state) not in _remembered(brief):
            brief += f"\nstale-ack-refused={ticket}:{state}{f' ({reading})' if reading else ''}"
    stale_tickets = {acked[0] for acked in stale}
    remembered = _remembered(brief)
    for ticket, state in _asked(refusal):
        if ticket in stale_tickets or (ticket, state) in remembered:
            continue
        if f"ticket-state-ack={ticket}:" not in brief:
            brief += f"\nticket-state-ack={ticket}:{state}"
    for covering in dict.fromkeys(_COVERED.findall(refusal)):
        if f"continues-pr={covering}" not in brief:
            brief = re.sub(rf"\ncites-pr={re.escape(covering)}(?!\d)", "", brief)
            brief += f"\ncontinues-pr={covering}"
            pr = covering
    for sited in dict.fromkeys(_SITE_OVERLAP.findall(refusal)):
        if not re.search(rf"-pr={re.escape(sited)}(?!\d)", brief):
            brief += f"\ncites-pr={sited}"
    for _ticket, lane, blocker in dict.fromkeys(_RESEND.findall(refusal)):
        if f"addresses-block={lane}" not in brief:
            brief += (
                f"\naddresses-block={lane}"
                f"\nFirst step: the newest TERMINAL of {lane} ended blocked: {blocker}. Remove that blocker before anything else."
            )
    for retired in dict.fromkeys(_RETIRED_HEAD.findall(refusal)):
        if f"supersedes-pr={retired}" not in brief:
            brief = re.sub(rf"\ncontinues-pr={re.escape(retired)}(?!\d)", "", brief)
            brief += f"\nsupersedes-pr={retired}"
            pr = "-" if pr == retired else pr
    for match in _CITES.finditer(refusal):
        cited = match.group(1) or match.group(2)
        if f"-pr={cited}" not in brief:
            brief += f"\ncites-pr={cited}"
    return brief, pr


def judge(
    brief: str,
    pr: str,
    exit_code: int,
    output: str,
    *,
    attempts: int,
    max_attempts: int,
) -> ModelPlacementVerdict:
    """The verdict of one placement run; ``attempts`` is how many counted tries the line already had."""
    refusal = refusal_text(output)
    # The earlier reason goes first: the ledger row keeps only the start of a reason.
    reason = _refused_both_ways(brief, refusal) + (
        refusal[:REASON_CHARS] or f"exit {exit_code} with no output"
    )

    def verdict(
        action: Literal["placed", "release", "refuse"],
        why: str,
        *,
        brief: str = brief,
        pr: str = pr,
        delay_seconds: int = 0,
        counted: bool = True,
        stops_run: bool = False,
    ) -> ModelPlacementVerdict:
        return ModelPlacementVerdict(
            action=action,
            reason=why,
            brief=brief,
            pr=pr,
            delay_seconds=delay_seconds,
            counted=counted,
            stops_run=stops_run,
        )

    if exit_code == EXIT_PLACED:
        return verdict("placed", "placed")
    if exit_code == EXIT_REFUSED and "PLACING lane=" in output:
        # The runner's receipt is on disk and the lane is still being placed: a second placement would make a second lane.
        return verdict("placed", "still-placing")
    if exit_code == EXIT_DUPLICATE_LANE:
        return verdict("placed", "lane-already-live")
    if exit_code == EXIT_NO_HOST or f"exit={EXIT_NO_HOST}" in output:
        return verdict("release", NO_HOST, counted=False, stops_run=True)
    if exit_code == EXIT_UNSTARTED and _HOST_CAP.search(output):
        # One host is full, not the lab: the line waits with no try spent, and the run goes on.
        return verdict("release", reason, counted=False)
    if HOST_FAULT in output and not any(m in output for m in LINE_OWN_REFUSALS):
        return verdict("release", reason, counted=False, stops_run=True)
    if CONTROLLER_KEEPS_OUT in output:
        return verdict("refuse", reason)
    # A newly cited pull request on the declared site always changes the brief, so these repairs run out on their own
    # and spend no attempt: a line on its last one, or a site several open pull requests change, is still sent again.
    sited = any(
        not re.search(rf"-pr={re.escape(found)}(?!\d)", brief)
        for found in _SITE_OVERLAP.findall(refusal)
    )
    if attempts + 1 >= max_attempts and not sited:
        return verdict("refuse", f"attempts={attempts + 1}: {reason}")
    if "REFUSED" not in refusal:
        return verdict("release", reason, delay_seconds=RETRY_DELAY_SECONDS)
    new_brief, new_pr = repaired(brief, pr, refusal)
    # Remembering a stale ack is not a repair: a brief that changed in nothing else would be sent again as it was.
    if (_STALE_MEMORY.sub("", new_brief).rstrip(), new_pr) != (
        _STALE_MEMORY.sub("", brief).rstrip(),
        pr,
    ):
        return verdict(
            "release",
            f"repaired: {reason}",
            brief=new_brief,
            pr=new_pr,
            counted=not sited,
        )
    if "REFUSED stale:" in refusal:
        return verdict("release", reason, brief=new_brief)
    if "is held by lane" in refusal:
        return verdict(
            "release",
            reason,
            brief=new_brief,
            delay_seconds=HELD_TICKET_DELAY_SECONDS,
        )
    return verdict("refuse", reason)


__all__ = [
    "NO_HOST",
    "RESEND_HELD",
    "RESEND_REFUSED",
    "ModelPlacementVerdict",
    "ModelResendRuling",
    "judge",
    "judge_resend",
    "refusal_text",
    "repaired",
]
