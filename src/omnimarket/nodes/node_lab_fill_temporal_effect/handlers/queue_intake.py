# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a lane queue line can be refused for by reading the line alone (OMN-27594).

The remote-lane runner refuses a brief with exit 3 only after a placement of 40 to 110 seconds, and the fill gives that
placement one of its few slots in the run. Of the 22 lines the Temporal fill sent that ended exit 3 between 18:04Z and
21:10Z on 2026-12-15, 14 were refused for a reason the line itself shows, and a refusal that can be read from the line
is made when the line is loaded, so it never takes a slot:

- an umbrella ticket with no ``Umbrella evidence:`` line (12 of 12 lines on the umbrella ticket were refused, none placed);
- a path to a local report the lab host does not hold (2); the door asks the runner's own check, ``HandlerBriefPrerequisites``;
- a ``continues-pr=`` the brief declares but the line's pull request cell does not carry (1 here, the runner's refusal
  that the CLAIM template has no ``pr=`` cell).

The other 8 were not the line's: 7 a ticket or pull request held by a live lane, a reading of the ledger at placement
time, and 1 a ticket Done in Linear, which the placement verdict repairs and sends back.

``parse_line`` runs this on every read of a line, so a line already in the store is refused by the plan step's own
malformed-line path, with no slot of the run taken.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path

from omnimarket.models.model_brief_prerequisites import (
    ModelBriefPrerequisitesRequest,
)
from omnimarket.models.model_umbrella_ticket import (
    ModelUmbrellaTicketRequest,
)
from omnimarket.nodes.node_brief_prerequisites_compute.container.container_brief_prerequisites_compute import (
    create_handler_brief_prerequisites,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.sources import read_admissions
from omnimarket.nodes.node_umbrella_ticket_compute.container.container_umbrella_ticket_compute import (
    create_handler_umbrella_ticket,
)

LAB_INPUT_FIX = "inline the content into the brief or the ticket comment, or run the line where it exists"
_CONTINUES = re.compile(r"continues-pr=([\w.-]+#\d+)")
_PR_CELL = re.compile(r"[\w.-]+#\d+")
_FENCE = ("```", "~~~")
#: The runner's lane-kind rule 3 lifts: an open-ended lane, or an escalation cell (``lane_kind_rules.json``).
_LANE_KIND_OPEN = re.compile(r"^[ \t]*Lane kind:[ \t]*open-ended[ \t]*$", re.MULTILINE)
_ESCALATION_CELL = re.compile(
    r"(?:^|[ |`])escalation_reason=(?:complexity:B[4-9]|sonnet-failed:[A-Za-z0-9][A-Za-z0-9_.:-]*)(?![\w.:-])",
    re.MULTILINE,
)
_OPUS_REASON = re.compile(r"^[ \t]*Opus reason:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE)
_PLACEHOLDERS = frozenset(
    {"-", "--", ".", "?", "n/a", "na", "nil", "none", "nothing", "tbd"}
)
ADMISSIONS_TAIL_BYTES = 4 * 1024 * 1024
ADMISSIONS_FILE = "admissions.jsonl"
STATE_DIR_ENV = "LANDING_STATE_DIR"
STATE_DIR_FALLBACK = ".local/state/omni/landing"

#: Answers why the landing controller keeps a pull request (``repo#n``) out, or "" when it admits it or says nothing.
KeptOut = Callable[[str], str]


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


def _umbrella_refusals(
    ticket: str, text: str, environ: Mapping[str, str] | None
) -> tuple[str, ...]:
    """The umbrella node's own refusals of a PR-opening lane on ``ticket`` with ``text``; an unreadable umbrella set raises
    NodeOverlayError, so no line is judged and none refused."""
    return (
        create_handler_umbrella_ticket()
        .handle(
            ModelUmbrellaTicketRequest(
                tickets=(ticket,), text=text, opens_pr=True, environ=environ
            )
        )
        .refusals
    )


def _lifts_rule_3(brief: str) -> bool:
    text = _unfenced(brief)
    if _LANE_KIND_OPEN.search(text) or _ESCALATION_CELL.search(text):
        return True
    return any(
        m.group(1).lower() not in _PLACEHOLDERS for m in _OPUS_REASON.finditer(text)
    )


def controller_kept_out_reader(
    environ: Mapping[str, str], home: Path | None = None
) -> KeptOut:
    """``kept_out(repo#n)`` from the landing controller's own admission record, the newest row per pull request: the record
    holds the controller's goal admission and its repository exclusion as it ran them. A record that cannot be read, or
    holds no row for the pull request, refuses nothing: the controller holds on nothing it cannot read either."""
    root = environ.get(STATE_DIR_ENV, "").strip()
    path = (
        Path(root) if root else (home or Path.home()) / STATE_DIR_FALLBACK
    ) / ADMISSIONS_FILE
    rows = read_admissions(path, ADMISSIONS_TAIL_BYTES) or {}

    def kept_out(ref: str) -> str:
        row = rows.get(ref)
        if row is None or row.get("event") != "kept_out":
            return ""
        why = " ".join(
            str(
                row.get("reason") or row.get("exclusion") or row.get("via") or ""
            ).split()
        )
        return (
            f"the landing controller recorded it kept out at {row.get('ts', 'an unrecorded time')}"
            + (f" ({why})" if why else "")
        )

    return kept_out


def intake_problems(
    ticket: str,
    pr: str,
    brief: str,
    *,
    model: str = "sonnet",
    kept_out: KeptOut | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Every refusal of the runner's own checks that the line's own cells show; none means the line may be placed."""
    problems: list[str] = []
    # An empty text is a lane with no evidence line: it is refused exactly when the ticket is in the umbrella set.
    if _umbrella_refusals(ticket, "", environ):
        if _umbrella_refusals(ticket, _unfenced(brief), environ):
            problems.append(
                f"umbrella ticket {ticket} cannot identify a lane's pull request, and the runner refuses it; "
                "fix: name a child ticket of it in the ticket cell, or carry an `Umbrella evidence: <reason>` line "
                "in the brief"
            )
        if "opus" not in model.lower() and not _lifts_rule_3(brief):
            problems.append(
                f"lane-kind rule 3: a Sonnet lane on umbrella ticket {ticket} is refused by the runner, evidence line or not; "
                "fix: add a `Lane kind: open-ended` line or an `escalation_reason=complexity:B4` cell, or name a child "
                "ticket of it in the ticket cell"
            )
    try:
        create_handler_brief_prerequisites().handle(
            ModelBriefPrerequisitesRequest(brief=brief, pinned_host=None)
        )
    except ValueError as exc:
        problems.append(f"LAB-INPUT-MISSING {exc}; fix: {LAB_INPUT_FIX}")
    problems.extend(
        f"the brief declares continues-pr={declared} but the pr cell is {pr}; fix: put {declared} in the pr cell, "
        "so the runner writes the pr= cell of the CLAIM"
        for declared in dict.fromkeys(_CONTINUES.findall(_unfenced(brief)))
        if declared != pr
    )
    if kept_out is not None and _PR_CELL.fullmatch(pr) and (why := kept_out(pr)):
        problems.append(
            f"the pr cell {pr} is a change the landing controller keeps out, and the runner refuses a worker on it: {why}; "
            "fix: name a change the controller admits, or put `-` in the pr cell"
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
