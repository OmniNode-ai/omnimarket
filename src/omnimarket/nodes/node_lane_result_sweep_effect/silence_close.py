# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Close a CLAIM whose lane has written no row for the silence limit, from the ledger alone (OMN-27818).

A CLAIM closes by a TERMINAL from its own lane. A lane that ends without one (a refused TERMINAL, a lost
runner, a lapsed login) leaves the CLAIM open for good, and nothing else holds a witness of its end.
This pass needs none: it reads CLAIM, TERMINAL and every other row type over the overlay look-back, takes
each lane whose newest CLAIM has no TERMINAL by the same lane at or after it, and reads the lane's newest
row of any type. Older than the overlay silence limit, the lane gets one closing TERMINAL
(``outcome=abandoned``, ``closes-CLAIM=<stamp>``, ``closed-by=lane-result-sweep``) written under the
dead lane's own name, because the ledger rule, the claim guard and the tracker refresh match a TERMINAL
to a CLAIM by lane. CLAIM and TERMINAL are joined by lane and stamp, never by stamp alone.

The limit, the look-back and the per-run cap come only from the overlay. The ledger grammar accepts a
second TERMINAL for one CLAIM, so the once-only rule is this pass's own: a closed CLAIM has a TERMINAL by
its lane at or after it, and the next run skips it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from omnimarket.models.model_reading import ModelLedgerEvidenceRow
from omnimarket.nodes.node_lane_result_sweep_effect.overlay import (
    ModelLaneResultSweepOverlay,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    read_queries,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

#: The row types of the ledger grammar. A lane's newest row may be of any of them.
_ROW_TYPES = (
    "CLAIM",
    "TERMINAL",
    "STATUS",
    "FRICTION",
    "CORRECTION",
    "RULING",
    "OPERATOR-CONSENT",
    "MSG",
    "ACK",
    "HOLD",
    "RELEASE",
)
_EMPTY = {"", "none", "-", "n/a", "null"}
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_CLOSED_BY = "lane-result-sweep"
_REASON = "not-attempted:unknown"


@dataclass(frozen=True)
class SilenceCloseOutcome:
    """The lanes closed (with the row appended), the silent CLAIMs left open, or the failure text."""

    closed: tuple[tuple[str, str], ...] = ()
    remaining: int = 0
    error: str = ""


def _cell(row: ModelLedgerEvidenceRow, name: str) -> str:
    value = row.cells.get(name, "").strip()
    return "" if value.lower() in _EMPTY else value


def _writer(row: ModelLedgerEvidenceRow) -> str:
    """The lane a row is by: its ``lane`` cell, or ``from`` for a MSG."""
    return _cell(row, "lane") or (_cell(row, "from") if row.row_type == "MSG" else "")


def close_silent_claims(
    overlay: ModelLaneResultSweepOverlay,
    ledger: ProtocolLedgerRowSource,
    appender: ProtocolReadingAppender | None,
    now: datetime,
    *,
    write: bool,
) -> SilenceCloseOutcome:
    settings = overlay.silence_close
    if settings is None:
        return SilenceCloseOutcome()
    until = now + timedelta(seconds=1)
    since = now - timedelta(seconds=settings.look_back_seconds)
    reads = read_queries(
        ledger,
        tuple(
            ModelLedgerQuery(since=since, until=until, row_type=kind)
            for kind in _ROW_TYPES
        ),
    )
    errors = list(dict.fromkeys(r.error for r in reads if r.error))
    if errors:
        return SilenceCloseOutcome(error="silence-close-unreadable:" + ";".join(errors))
    newest: dict[str, datetime] = {}
    last_terminal: dict[str, datetime] = {}
    named: set[tuple[str, str]] = set()
    claims: dict[str, ModelLedgerEvidenceRow] = {}
    for row in (row for read in reads for row in read.rows):
        lane = _writer(row)
        if not lane:
            continue
        newest[lane] = max(newest.get(lane, row.stamp), row.stamp)
        if row.row_type == "TERMINAL":
            last_terminal[lane] = max(last_terminal.get(lane, row.stamp), row.stamp)
            named.add((lane, _cell(row, "closes-claim")))
        elif row.row_type == "CLAIM" and (
            lane not in claims or row.stamp >= claims[lane].stamp
        ):
            claims[lane] = row
    limit = timedelta(seconds=settings.silence_seconds)
    silent = sorted(
        (
            (lane, claim)
            for lane, claim in claims.items()
            if (lane, claim.stamp.strftime(_STAMP_FORMAT)) not in named
            and not (lane in last_terminal and last_terminal[lane] >= claim.stamp)
            and now - newest[lane] > limit
        ),
        key=lambda pair: (pair[1].stamp, pair[0]),
    )
    batch = silent[: settings.cap]
    if not write or appender is None:
        return SilenceCloseOutcome(remaining=len(silent))
    closed: list[tuple[str, str]] = []
    for lane, claim in batch:
        claim_at = claim.stamp.strftime(_STAMP_FORMAT)
        ticket = _cell(claim, "ticket")
        worktree = _cell(claim, "worktree")
        cells = [
            f"lane={lane}",
            *([f"ticket={ticket}"] if ticket else []),
            f"actor={overlay.publish.actor}",
            "model=none",
            "friction=none",
            "outcome=abandoned",
            f"closes-CLAIM={claim_at}",
            f"closed-by={_CLOSED_BY}",
            f"worktree=kept:{worktree}:not-removed-by-sweep"
            if worktree
            else "worktree=none",
            f"delegated=0 delegation_reason={_REASON}",
            f"lane {lane} wrote no row since {newest[lane].strftime(_STAMP_FORMAT)}, "
            f"silent over {settings.silence_seconds} seconds with no TERMINAL after its CLAIM; "
            "closed by the lane result sweep from the ledger alone",
        ]
        row_text = f"{now.strftime(_STAMP_FORMAT)} | TERMINAL | " + " | ".join(cells)
        request_id = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"silence-close|{lane}|{claim_at}")
        )
        outcome = appender.append(row_text + "\n", request_id)
        if not outcome.ok:
            return SilenceCloseOutcome(
                closed=tuple(closed),
                remaining=len(silent) - len(closed),
                error=f"append-failed:{outcome.status}",
            )
        closed.append((lane, row_text))
    return SilenceCloseOutcome(
        closed=tuple(closed), remaining=len(silent) - len(closed)
    )
