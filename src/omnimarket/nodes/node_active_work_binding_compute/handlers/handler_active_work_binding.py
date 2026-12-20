# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""List the open tracker rows whose next step names a change and binds nothing.

The tracker's next-step cell is prose and no check read it, so a row whose lane ended merged
or partial could keep a next sentence with no queue line, pull request or ticket behind it.
A row is bound when its state is DONE or STANDING, when the next step is an ask to a named
person (``ask @handle``), or when the next step names a queue line that holds an open CLAIM,
an open pull request (``repo#number``), or a ticket (in the tickets cell or the next step)
whose criteria quote the next-step sentence. Pure: the caller reads the files and passes the
three inputs in.
"""

from __future__ import annotations

import re

from omnimarket.models.active_work_binding.model_active_work_binding_request import (
    ModelActiveWorkBindingRequest,
)
from omnimarket.models.active_work_binding.model_active_work_binding_result import (
    ModelActiveWorkBindingResult,
    ModelBoundRow,
    ModelUnboundRow,
)
from omnimarket.models.active_work_binding.model_active_work_row import (
    ModelActiveWorkRow,
)

_CLOSED_STATES = frozenset({"DONE", "STANDING"})
_NO_CHANGE = frozenset({"", "-", "—", "none", "n/a"})
_ASK_PERSON = re.compile(r"^\s*asks?\s+@[\w-]+", re.IGNORECASE)
_PR_REF = re.compile(r"[\w.-]+#\d+")
_TICKET_REF = re.compile(r"OMN-\d+")
_TOKEN = re.compile(r"[A-Za-z0-9_.-]+")
_MISSING = (
    "no queue line with an open CLAIM, open pull request, or ticket whose criteria "
    "quote the next step"
)
_MIN_TABLE_CELLS = 9


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def parse_tracker_rows(text: str) -> tuple[ModelActiveWorkRow, ...]:
    """Parse the tracker table; comment lines, the header and the separator are skipped."""
    rows: list[ModelActiveWorkRow] = []
    header: list[str] | None = None
    in_table = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            in_table = False
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if not in_table:
            # The first row of each table block is its header; a block resets it.
            in_table = True
            header = [c.lower() for c in cells]
            continue
        if header is None:
            continue
        if len(cells) < _MIN_TABLE_CELLS:
            continue
        by_name = dict(zip(header, cells, strict=False))
        if "state" not in by_name or "next step" not in by_name:
            continue
        rows.append(
            ModelActiveWorkRow(
                row_id=by_name.get("id", ""),
                state=by_name.get("state", ""),
                tickets=by_name.get("tickets", by_name.get("ticket", "")),
                next_step=by_name.get("next step", ""),
                pr=by_name.get("pr", ""),
                owner=by_name.get("owner", ""),
            )
        )
    return tuple(rows)


class HandlerActiveWorkBinding:
    """Pure: reads no file and runs no command."""

    def handle(
        self, request: ModelActiveWorkBindingRequest
    ) -> ModelActiveWorkBindingResult:
        unbound: list[ModelUnboundRow] = []
        bound: list[ModelBoundRow] = []
        for row in request.rows:
            try:
                reason = self._binding(row, request)
            except (ValueError, KeyError) as exc:
                # The failure terminal publishes a result that carries a cause.
                return ModelActiveWorkBindingResult(
                    terminal_failure_cause=f"row {row.row_id}: {exc}"
                )
            if reason is None:
                unbound.append(
                    ModelUnboundRow(
                        row_id=row.row_id,
                        next_step=row.next_step,
                        missing_binding=_MISSING,
                    )
                )
            else:
                bound.append(ModelBoundRow(row_id=row.row_id, bound_by=reason))
        return ModelActiveWorkBindingResult(unbound=tuple(unbound), bound=tuple(bound))

    @staticmethod
    def _binding(
        row: ModelActiveWorkRow, request: ModelActiveWorkBindingRequest
    ) -> str | None:
        state = row.state.strip().upper()
        if state in _CLOSED_STATES:
            return f"state {state}"
        step = row.next_step.strip()
        if step.lower() in _NO_CHANGE:
            return "no change named in the next step"
        if _ASK_PERSON.match(step):
            return "ask to a named person"
        for token in _TOKEN.findall(step):
            if token in request.claim_lines:
                return f"queue line {token} holds an open CLAIM"
        for pr in _PR_REF.findall(step):
            if pr in request.open_prs:
                return f"pull request {pr} is open"
        sentence = _norm(step)
        tickets = dict.fromkeys(
            _TICKET_REF.findall(row.tickets) + _TICKET_REF.findall(step)
        )
        for ticket in tickets:
            if sentence in _norm(request.ticket_criteria.get(ticket, "")):
                return f"ticket {ticket} criteria quote the next step"
        return None
