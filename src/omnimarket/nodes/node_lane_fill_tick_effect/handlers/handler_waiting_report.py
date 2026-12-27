# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which lines a fill pass tells its parent lane about, as one MSG row, once per line and reason (OMN-28116)."""

from __future__ import annotations

import re
from datetime import UTC
from uuid import NAMESPACE_URL, uuid5

from omnimarket.nodes.node_lane_fill_tick_effect.models.model_waiting_report import (
    ModelWaitingLine,
    ModelWaitingReportPlan,
    ModelWaitingReportRequest,
)

_REASON_CHARS = 120
#: Text the ledger refuses in a MSG; a runner's refusal may quote it.
_CONSENT_SHAPED = re.compile(
    r"APPROVED SCOPE|OUT OF SCOPE|OPERATOR-CONSENT|ROTATION-CONSENT|approved_by=|consent=",
    re.IGNORECASE,
)


def _said(reason: str) -> str:
    one_line = " ".join(reason.replace("|", "/").split())
    return _CONSENT_SHAPED.sub("[marker]", one_line)[:_REASON_CHARS]


def line_key(line: ModelWaitingLine) -> str:
    """The line and its reason. Digits are dropped, so a reason that carries a time or a count is one reason."""
    return f"{line.lane}:{re.sub(r'[0-9]+', '#', _said(line.reason))}"


def _named(line: ModelWaitingLine) -> str:
    age = "unknown" if line.age_s is None else f"{line.age_s}s"
    return f"{line.lane} age={age} reason={_said(line.reason)}"


def _pages(lines: list[str], limit: int | None) -> list[list[str]]:
    """``lines`` in order, cut into pages of at most ``limit`` characters; a longer line has a page of its own."""
    pages: list[list[str]] = []
    size = 0
    for line in lines:
        if not pages or (limit is not None and size + len(line) + 2 > limit):
            pages.append([])
            size = 0
        pages[-1].append(line)
        size += len(line) + 2
    return pages


class HandlerWaitingReport:
    """Pure: the lines read in, one MSG row out, and a further row for each further page of held lines."""

    def handle(self, request: ModelWaitingReportRequest) -> ModelWaitingReportPlan:
        due = [
            *request.closed,
            *(
                line
                for line in request.waiting
                if request.nothing_placed
                or (line.p0 and (line.age_s is None or line.age_s > request.p0_after_s))
            ),
        ]
        sent = set(request.sent)
        new: dict[str, ModelWaitingLine] = {}
        for line in due:
            if line_key(line) not in sent:
                new.setdefault(line_key(line), line)
        held = {f"held:{line.lane}:{line.send_no}": line for line in request.held}
        fresh = {
            key: line for key, line in held.items() if key not in set(request.held_sent)
        }
        if not (new or fresh):
            return ModelWaitingReportPlan()
        stamp = request.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        first = request.first_placement_after_s
        spent = (
            f"first_placement_after_s={first}"
            if first is not None
            else f"first_placement_after_s=not-started | spent_s={request.spent_s}"
        )
        named = "; ".join(_named(line) for line in new.values())
        pages: list[list[str]] = []
        if fresh:
            oldest = sorted(held.values(), key=lambda line: -(line.age_s or 0))
            pages = _pages([_named(line) for line in oldest], request.page_chars)
        told = tuple(sorted({*new, *fresh}))
        rows: list[tuple[str, str]] = []
        for number in range(max(1, len(pages))):
            parts = [f"waiting report: {named}"] if new and number == 0 else []
            if pages:
                page = f" page={number + 1}/{len(pages)}" if len(pages) > 1 else ""
                parts.append(f"held={len(held)}{page}: " + "; ".join(pages[number]))
            sender = f"{request.sender}" + (f"-{number + 1}" if number else "")
            rows.append(
                (
                    f"{stamp} | MSG | from={request.sender} | to={request.parent} "
                    f"| id={stamp}-{sender} | {spent} | {' | '.join(parts)}",
                    str(
                        uuid5(
                            NAMESPACE_URL,
                            "onex:fill-waiting:" + "\n".join((*told, str(number))),
                        )
                    ),
                )
            )
        return ModelWaitingReportPlan(
            row=rows[0][0],
            request_id=rows[0][1],
            more=tuple(rows[1:]),
            keys=tuple(new),
            held_keys=tuple(held) if fresh else request.held_sent,
            lanes=tuple(line.lane for line in {**new, **fresh}.values()),
        )


__all__ = ["HandlerWaitingReport", "line_key"]
