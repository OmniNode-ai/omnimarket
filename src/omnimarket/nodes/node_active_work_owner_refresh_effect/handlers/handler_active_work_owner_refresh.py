# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refresh the owner and action cells of the active-work rows (OMN-27723).

For each tracker row naming an open pull request, one landing PR owner verdict command is sent
through the injected dispatch, and its answer is written into the row's owner cell and action cell
(the ``action`` column, else ``next step``). A row whose PRs all read controller loses a leading
STALLED state. A refused or unanswered row is left exactly as it was. Reads no file: the caller
passes the tracker text and the tick line and writes the returned text.
"""

from __future__ import annotations

import json
import re

from omnimarket.nodes.node_active_work_owner_refresh_effect.models.model_active_work_owner_refresh import (
    ModelActiveWorkOwnerRefreshRequest,
    ModelActiveWorkOwnerRefreshResult,
    ModelActiveWorkVerdictCommand,
    ModelVerdictReply,
)
from omnimarket.nodes.node_active_work_owner_refresh_effect.protocols.protocol_verdict_dispatch import (
    ProtocolVerdictDispatch,
)

_PR_REF = re.compile(r"[\w.-]+#\d+")
_CELL_SPLIT = re.compile(r"(?<!\\)\|")
_SEPARATOR = re.compile(r":?-{2,}:?")
_STALLED = re.compile(r"^STALLED\b")
_IN_FLIGHT = "IN-FLIGHT"
_CONTROLLER = "controller"
_PR_COLUMNS = ("pr", "pr state")
_OWNER_COLUMNS = ("owner", "owner reading")
_ACTION_COLUMNS = ("action", "next step")
# The tick keys the verdict reads; the rest of the line is not sent.
_TICK_KEYS = ("ts", "pr_reasons", "worker_gated", "leases")


def _slim_tick(line: str) -> str:
    """The keys of the tick the verdict reads; an unreadable line goes unchanged for the verdict to refuse."""
    try:
        tick = json.loads(line)
    except ValueError:
        return line
    if not isinstance(tick, dict):
        return line
    slim = {key: tick[key] for key in _TICK_KEYS if key in tick}
    classes = tick.get("landing_classes")
    if isinstance(classes, dict):
        slim["landing_classes"] = {"deferred": classes.get("deferred", [])}
    return json.dumps(slim, separators=(",", ":"))


def _column(header: list[str], names: tuple[str, ...]) -> int | None:
    return next((header.index(name) for name in names if name in header), None)


def _cell(value: str) -> str:
    return " ".join(value.replace("|", "/").split())


def _joined(prs: list[str], values: list[str]) -> str:
    """One value when every PR reads the same, else each PR's own value."""
    if len(set(values)) == 1:
        return values[0]
    return "; ".join(f"{pr}: {value}" for pr, value in zip(prs, values, strict=True))


class HandlerActiveWorkOwnerRefresh:
    """Sends one verdict command per open-PR row and writes its two cells."""

    def __init__(self, *, dispatch: ProtocolVerdictDispatch) -> None:
        self._dispatch = dispatch

    def handle(
        self, request: ModelActiveWorkOwnerRefreshRequest
    ) -> ModelActiveWorkOwnerRefreshResult:
        tick_line = _slim_tick(request.tick_line)
        lines = request.tracker_text.split("\n")
        header: list[str] | None = None
        written: list[str] = []
        refusals: list[str] = []
        sent = 0
        for index, line in enumerate(lines):
            stripped = line.strip()
            if not stripped.startswith("|"):
                header = None
                continue
            cells = [
                c.strip()
                for c in _CELL_SPLIT.split(stripped.removeprefix("|").removesuffix("|"))
            ]
            if all(_SEPARATOR.fullmatch(c) for c in cells if c):
                continue
            if header is None:
                header = [c.lower() for c in cells]
                continue
            pr_at = _column(header, _PR_COLUMNS)
            if pr_at is None or pr_at >= len(cells):
                continue
            prs = [
                pr
                for pr in dict.fromkeys(_PR_REF.findall(cells[pr_at]))
                if pr in request.open_prs
            ]
            if not prs:
                continue
            row_id = cells[header.index("id")] if "id" in header else str(index + 1)
            owner_at = _column(header, _OWNER_COLUMNS)
            action_at = _column(header, _ACTION_COLUMNS)
            if owner_at is None or action_at is None or len(cells) != len(header):
                refusals.append(
                    f"row {row_id}: the row has no owner and action cells to write"
                )
                continue
            command = ModelActiveWorkVerdictCommand(
                now=request.now,
                tick_line=tick_line,
                prs=prs,
                controller_tick_at=request.controller_tick_at,
            )
            sent += 1
            answer = self._dispatch.request_verdict(
                command.model_dump(exclude_none=True)
            )
            if answer is None:
                refusals.append(f"row {row_id}: no verdict answer came")
                continue
            reply = ModelVerdictReply.model_validate(answer)
            by_pr = {row.pr: row for row in reply.rows}
            if reply.status != "read" or any(pr not in by_pr for pr in prs):
                refusals.append(
                    f"row {row_id}: {reply.refusal or 'the verdict did not name every PR'}"
                )
                continue
            owners = [by_pr[pr].owner for pr in prs]
            cells[owner_at] = _cell(_joined(prs, owners))
            cells[action_at] = _cell(_joined(prs, [by_pr[pr].action for pr in prs]))
            if "state" in header and all(owner == _CONTROLLER for owner in owners):
                state_at = header.index("state")
                cells[state_at] = _STALLED.sub(_IN_FLIGHT, cells[state_at])
            lines[index] = f"| {' | '.join(cells)} |"
            written.append(row_id)
        if refusals:
            status = "partial" if written else "refused"
        else:
            status = "written" if written else "nothing_to_read"
        return ModelActiveWorkOwnerRefreshResult(
            status=status,
            tracker_text="\n".join(lines),
            commands_sent=sent,
            written_rows=written,
            refusals=refusals,
        )


__all__ = ["HandlerActiveWorkOwnerRefresh"]
