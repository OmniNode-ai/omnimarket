# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The goal check's ruling-admission check as a pure compute (OMN-18255).

A goal RULING (a ``RULING`` row with the typed cell ``kind=goal``) makes work a goal, but the landing
controller admits a change only when its ticket is a root of the goal rule, or a descendant of one. A goal
ruling nobody added to ``ticket_roots`` left every change of its tickets kept out as unlisted (the lab
Kubernetes goal of 2026-12-13T03:34:29Z). This handler is handed the ledger text and the roots and prints
``MISSING goal-ruling-unadmitted`` for each goal RULING row whose ``ticket=`` cell is not a root. It reads
no file, runs no process and has no clock.

An input it could not read never prints as fine: an empty ledger, no roots, or a goal RULING row with no
``ticket=`` cell prints ``UNKNOWN``; a ledger with no goal RULING row prints a ``NOTE``.
"""

from __future__ import annotations

from omnimarket.nodes.node_throughput_goal_check_compute.handlers.handler_goal_scope_stale import (
    CELL_SEPARATOR,
    ledger_row_is_goal_ruling,
)
from omnimarket.nodes.node_throughput_goal_check_compute.models.model_goal_ruling_admission import (
    ModelGoalRulingAdmissionRequest,
    ModelGoalRulingAdmissionResult,
)

GOAL_RULING_UNADMITTED = "goal-ruling-unadmitted"
TICKET_CELL = "ticket="


def _ticket(cells: list[str]) -> str | None:
    for cell in cells[2:]:
        if cell.strip().startswith(TICKET_CELL):
            return cell.strip()[len(TICKET_CELL) :].strip() or None
    return None


class HandlerGoalRulingAdmission:
    """Prints ``MISSING goal-ruling-unadmitted`` for each goal RULING row whose ticket is no root of the goal rule."""

    def handle(
        self, request: ModelGoalRulingAdmissionRequest
    ) -> ModelGoalRulingAdmissionResult:
        if not request.ledger_text.strip():
            return ModelGoalRulingAdmissionResult(
                lines=[
                    f"UNKNOWN {GOAL_RULING_UNADMITTED} | the ledger text is empty, so no goal RULING row was read"
                ]
            )
        roots = {root.strip() for root in request.ticket_roots if root.strip()}
        if not roots:
            return ModelGoalRulingAdmissionResult(
                lines=[
                    f"UNKNOWN {GOAL_RULING_UNADMITTED} | the goal rule holds no ticket roots, so no admission was judged"
                ]
            )
        rows = [
            row.strip().split(CELL_SEPARATOR)
            for row in request.ledger_text.splitlines()
            if ledger_row_is_goal_ruling(row)
        ]
        if not rows:
            return ModelGoalRulingAdmissionResult(
                lines=[
                    f"NOTE {GOAL_RULING_UNADMITTED} | no goal RULING row on the ledger"
                ]
            )
        lines: list[str] = []
        for cells in rows:
            stamp = cells[0].strip()
            ticket = _ticket(cells)
            if ticket is None:
                lines.append(
                    f"UNKNOWN {GOAL_RULING_UNADMITTED} | goal RULING {stamp} names no ticket= cell, so its admission cannot be judged"
                )
            elif ticket not in roots:
                lines.append(
                    f"MISSING {GOAL_RULING_UNADMITTED} | ruling={stamp} ticket={ticket}"
                )
        return ModelGoalRulingAdmissionResult(lines=lines)


__all__ = ["GOAL_RULING_UNADMITTED", "HandlerGoalRulingAdmission"]
