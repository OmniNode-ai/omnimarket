# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a lane queue line can be refused for by reading the line alone (OMN-27594).

The remote-lane runner refuses a brief with exit 3 only after a placement of 40 to 110 seconds, and the fill gives that
placement one of its few slots in the run. Of the 22 lines the Temporal fill sent that ended exit 3 between 18:04Z and
21:10Z on 2026-12-15, 14 were refused for a reason the line itself shows, and a refusal that can be read from the line
is made when the line is loaded, so it never takes a slot:

- an umbrella ticket with no ``Umbrella evidence:`` line (12 of 12 lines on the umbrella ticket were refused, none placed);
- a path under a Mac user's home directory, which no lab host has (2);
- a ``continues-pr=`` the brief declares but the line's pull request cell does not carry (1 here, the runner's refusal
  that the CLAIM template has no ``pr=`` cell).

The other 8 were not the line's: 7 a ticket or pull request held by a live lane, a reading of the ledger at placement
time, and 1 a ticket Done in Linear, which the placement verdict repairs and sends back.

``parse_line`` runs this on every read of a line, so a line already in the store is refused by the plan step's own
malformed-line path, with no slot of the run taken.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_dispatch_brief_shape_compute.handlers.handler_dispatch_brief_shape import (
    UMBRELLA_EVIDENCE_RE,
    UMBRELLA_TICKETS,
)

LAB_INPUT_FIX = "inline the content into the brief or the ticket comment, or run the line where it exists"
#: An absolute path under a Mac's user folders. A path relative to the registry or the home directory may exist on the lab
#: host that takes the line, and the runner reads the host for it; this one never does.
_MAC_PATH = re.compile(r"(?<![\w.$~/-])/(?:Users|Volumes)/[^\s<>'\"`)]*[\w/@+-]")
_CONTINUES = re.compile(r"continues-pr=([\w.-]+#\d+)")
_FENCE = ("```", "~~~")


def _unfenced(brief: str) -> str:
    """The brief without its fenced examples, which quote text and declare nothing."""
    kept: list[str] = []
    fence: str | None = None
    for line in brief.splitlines():
        marker = line.strip()[:3]
        if marker in _FENCE:
            fence = None if fence == marker else marker if fence is None else fence
        elif fence is None:
            kept.append(line)
    return "\n".join(kept)


def _has_umbrella_evidence(brief: str) -> bool:
    for line in _unfenced(brief).splitlines():
        found = UMBRELLA_EVIDENCE_RE.match(line)
        if found and not re.fullmatch(r"<[^>]*>", found.group("reason")):
            return True
    return False


def intake_problems(ticket: str, pr: str, brief: str) -> tuple[str, ...]:
    """Every refusal of the runner's brief check that the line's own cells show; none means the line may be placed."""
    problems: list[str] = []
    if ticket in UMBRELLA_TICKETS and not _has_umbrella_evidence(brief):
        problems.append(
            f"umbrella ticket {ticket} cannot identify a lane's pull request, and the runner refuses a Sonnet lane on "
            "its criteria (lane-kind rule 3); fix: name a child ticket of it in the ticket cell, or carry an "
            "`Umbrella evidence: <reason>` line in the brief"
        )
    problems.extend(
        f"LAB-INPUT-MISSING {path} is a path on a Mac, which no lab host has; fix: {LAB_INPUT_FIX}"
        for path in dict.fromkeys(_MAC_PATH.findall(_unfenced(brief)))
    )
    problems.extend(
        f"the brief declares continues-pr={declared} but the pr cell is {pr}; fix: put {declared} in the pr cell, "
        "so the runner writes the pr= cell of the CLAIM"
        for declared in dict.fromkeys(_CONTINUES.findall(_unfenced(brief)))
        if declared != pr
    )
    return tuple(problems)


#: The line a brief carries so the lane knows when the state it claims was measured.
READ_AT_RE = re.compile(
    r"^Read at:\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)\s*$", re.MULTILINE
)
READ_AT_FIX = (
    "carry a `Read at: <ISO UTC>` line (for example `Read at: 2026-12-16T03:00:00Z`) stating when the state the brief "
    "claims was read, so the lane can tell how old each claim is"
)


def read_at(brief: str) -> str | None:
    """The brief's own ``Read at:`` time, or None when it states none."""
    found = READ_AT_RE.search(_unfenced(brief))
    return found.group(1) if found else None
