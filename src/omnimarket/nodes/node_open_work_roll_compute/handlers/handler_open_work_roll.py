# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open-work roll (OMN-25981): pure, the tracker text, ledger rows, lane sightings, pull request states and a clock in.

A due row whose every named owner reads healthy now has only its next-check cell rewritten and its one trailing
``[checked HH:MMZ <what was read>]`` stamp replaced. An owner that cannot be read is never rolled and is printed UNREAD.
A row whose lane ended or is silent, whose owner is NONE or whose named pull request is merged or closed becomes an
unowned item. A row with no parseable date, or a closed marker (DONE or CLOSED) at the start of its next-check cell, prints NO-DATE.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from omnimarket.nodes.node_item_owner_dispatch_effect.handlers.item_fold import (
    lane_activity,
    moment,
)
from omnimarket.nodes.node_open_work_roll_compute.models import (
    EnumPrState,
    ModelOpenRow,
    ModelOpenWorkRollRequest,
    ModelOpenWorkRollResult,
    ModelUnownedRow,
    ModelUnreadRow,
)

_CELL_TIME = "%Y-%m-%dT%H:%MZ"
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?Z?)?")
_PR_REF = re.compile(r"[A-Za-z0-9_.-]+#\d+")
_CHECKED = re.compile(r"\s*\[checked [^\]]*\]")
_CLOSED = re.compile(r"\b(?:DONE|CLOSED)\b", re.IGNORECASE)
_OWNER_TOKEN = re.compile(r"[^\s(:,]+")
_LANE = re.compile(r"[a-z0-9][a-z0-9-]*")
_SEPARATOR = re.compile(r"^\|?[\s:|-]+\|?$")


def _parse_time(text: str) -> datetime | None:
    found = _DATE.search(text)
    if found is None:
        return None
    value = found.group(0).rstrip("Z")
    for form in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, form).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


_QUEUE_ENDED = frozenset({"refused", "released", "held"})
_OUTCOME = re.compile(r"^outcome=(\S+)$")


def _terminal_outcome(rows: tuple[str, ...], lane: str) -> str:
    """The outcome cell of the lane's newest TERMINAL row, or empty when it carries none."""
    found = ""
    newest = ""
    for row in rows:
        cells = [c.strip() for c in row.split("|")]
        if len(cells) < 3 or cells[1] != "TERMINAL" or f"lane={lane}" not in cells:
            continue
        if cells[0] >= newest:
            newest = cells[0]
            found = next((m.group(1) for c in cells if (m := _OUTCOME.match(c))), "")
    return found


@dataclass
class _Reading:
    """One owner's reading: healthy (with what was read), failed (an unowned item) or unread."""

    kind: str
    detail: str
    park: datetime | None = None


class HandlerOpenWorkRoll:
    """Pure: tracker table text and the facts about each owner in, the rolled table and the reading out."""

    def handle(self, request: ModelOpenWorkRollRequest) -> ModelOpenWorkRollResult:
        now = moment(request.now)
        lines = request.table_text.split("\n")
        rolled: list[str] = []
        unowned: list[ModelUnownedRow] = []
        unread: list[ModelUnreadRow] = []
        no_date: list[str] = []
        open_rows: list[ModelOpenRow] = []
        in_open = False
        columns: dict[str, int] | None = None
        for number, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("#"):
                in_open = stripped.lstrip("#").strip().lower() == request.open_section
                columns = None
                continue
            if not (in_open and stripped.startswith("|")):
                continue
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if columns is None:
                columns = self._columns(cells)
                continue
            if _SEPARATOR.match(stripped) or not columns:
                continue
            ref = cells[0] if cells else ""
            next_cell = cells[columns["next"]] if columns["next"] < len(cells) else ""
            due = _parse_time(next_cell)
            open_rows.append(self._open_row(cells, columns, now))
            if not due or _CLOSED.search(next_cell):
                no_date.append(ref)
                continue
            if due > now:
                continue
            owner_cell = (
                cells[columns["owner"]] if columns["owner"] < len(cells) else ""
            )
            readings = self._read_owners(owner_cell, line, request, now)
            failed = [(o, r) for o, r in readings if r.kind == "failed"]
            unreadable = [(o, r) for o, r in readings if r.kind == "unread"]
            if failed:
                unowned.append(
                    ModelUnownedRow(
                        row_ref=ref, owner=failed[0][0], reason=failed[0][1].detail
                    )
                )
            elif unreadable:
                unread.append(
                    ModelUnreadRow(
                        row_ref=ref,
                        reason=f"{unreadable[0][0]}: {unreadable[0][1].detail}",
                    )
                )
            else:
                lines[number] = self._roll(cells, columns, readings, now, request)
                rolled.append(ref)
        out_lines = [
            f"UNOWNED {u.row_ref} owner={u.owner}: {u.reason}" for u in unowned
        ]
        out_lines += [f"NO-DATE {ref}" for ref in no_date]
        out_lines += [f"UNREAD {u.row_ref}: {u.reason}" for u in unread]
        printed = len(unowned) + len(no_date)
        count = f"rolled={len(rolled)} printed={printed} unread={len(unread)}"
        return ModelOpenWorkRollResult(
            table_text="\n".join(lines),
            open_rows=tuple(open_rows),
            rolled=tuple(rolled),
            unowned=tuple(unowned),
            unread=tuple(unread),
            no_date=tuple(no_date),
            lines=(*out_lines, count),
            count_line=count,
        )

    @staticmethod
    def _columns(header: list[str]) -> dict[str, int]:
        found: dict[str, int] = {}
        for index, name in enumerate(header):
            lowered = name.lower()
            if "owner" in lowered:
                found.setdefault("owner", index)
            elif "step" in lowered:
                found.setdefault("step", index)
            elif "next" in lowered or "check" in lowered:
                found.setdefault("next", index)
            elif "notes" in lowered:
                found.setdefault("notes", index)
        # A table whose only next column is "Next step" keeps its time in that column.
        if "step" in found:
            found.setdefault("next", found["step"])
        return found if {"owner", "next"} <= found.keys() else {}

    @staticmethod
    def _open_row(
        cells: list[str], columns: dict[str, int], now: datetime
    ) -> ModelOpenRow:
        def cell(index: int) -> str:
            return cells[index] if index < len(cells) else ""

        owner_cell = cell(columns["owner"])
        park = (
            _parse_time(owner_cell)
            if owner_cell.lower().startswith("operator")
            else None
        )
        step = cell(columns.get("step", columns.get("notes", len(cells))))
        return ModelOpenRow(
            row_ref=cells[0] if cells else "",
            owner_cell=owner_cell,
            next_step=_CHECKED.sub("", step).strip(),
            closed=_CLOSED.search(cell(columns["next"])) is not None,
            parked=park is not None and park > now,
        )

    def _read_owners(
        self,
        owner_cell: str,
        row_line: str,
        request: ModelOpenWorkRollRequest,
        now: datetime,
    ) -> list[tuple[str, _Reading]]:
        found = _OWNER_TOKEN.match(owner_cell.strip())
        token = found.group(0) if found else "NONE"
        lowered = token.lower()
        readings: list[tuple[str, _Reading]] = []
        if lowered == "none":
            readings.append((token, _Reading("failed", "owner is NONE")))
        elif lowered.startswith("operator"):
            park = _parse_time(owner_cell)
            if park is None:
                readings.append((token, _Reading("unread", "park has no date")))
            elif park > now:
                readings.append(
                    (
                        token,
                        _Reading("ok", f"park until {park.strftime(_CELL_TIME)}", park),
                    )
                )
            else:
                readings.append(
                    (token, _Reading("failed", "operator park date has passed"))
                )
        elif lowered == request.landing_owner:
            readings.append((token, self._read_landing(row_line, request)))
        elif _LANE.fullmatch(lowered):
            queued = self._read_queue(token, request)
            readings.append((token, queued or self._read_lane(token, request, now)))
        else:
            readings.append((token, _Reading("unread", "owner form not recognised")))
        return readings

    @staticmethod
    def _read_landing(row_line: str, request: ModelOpenWorkRollRequest) -> _Reading:
        refs = list(dict.fromkeys(_PR_REF.findall(row_line)))
        if not refs:
            return _Reading("unread", "no pull request named on the row")
        states = [(ref, request.pr_states.get(ref, EnumPrState.UNREAD)) for ref in refs]
        for ref, state in states:
            if state in (EnumPrState.MERGED, EnumPrState.CLOSED):
                return _Reading("failed", f"{ref} is {state.value}")
        for ref, state in states:
            if state is EnumPrState.UNREAD:
                return _Reading("unread", f"{ref} state not read")
        return _Reading(
            "ok", "pull requests " + " ".join(f"{r} open" for r, _ in states)
        )

    @staticmethod
    def _read_queue(lane: str, request: ModelOpenWorkRollRequest) -> _Reading | None:
        reason = request.queue_reasons.get(lane)
        if reason is None:
            return None
        if reason.split(":", 1)[0].strip().lower() in _QUEUE_ENDED:
            return _Reading("failed", reason)
        return None

    @staticmethod
    def _read_lane(
        lane: str, request: ModelOpenWorkRollRequest, now: datetime
    ) -> _Reading:
        if request.ledger_unread_reason:
            return _Reading("unread", request.ledger_unread_reason)
        claim, terminal, last = lane_activity(request.ledger_rows, lane)
        if last is None:
            where = ", ".join(request.sources) or "the inputs given"
            return _Reading("unread", f"no row for the lane in {where}")
        if terminal is not None and (claim is None or terminal >= claim):
            outcome = _terminal_outcome(request.ledger_rows, lane)
            return _Reading(
                "failed",
                f"lane ended at {terminal}"
                + (f" outcome={outcome}" if outcome else ""),
            )
        if claim is None:
            return _Reading("failed", "lane has no CLAIM")
        window = now - timedelta(minutes=request.liveness_minutes)
        seen = [moment(last)] if last else []
        seen += [
            moment(r.at) for r in request.lane_sightings if r.lane == lane and r.running
        ]
        if not seen or max(seen) < window:
            return _Reading("failed", f"lane silent since {last or 'never'}")
        return _Reading(
            "ok", f"lane {lane} claim, last sign {max(seen).strftime('%H:%MZ')}"
        )

    @staticmethod
    def _roll(
        cells: list[str],
        columns: dict[str, int],
        readings: list[tuple[str, _Reading]],
        now: datetime,
        request: ModelOpenWorkRollRequest,
    ) -> str:
        nxt = now + timedelta(minutes=request.roll_minutes)
        parks = [r.park for _, r in readings if r.park is not None]
        if parks:
            nxt = min([nxt, *parks]) if len(parks) < len(readings) else min(parks)
        cells = list(cells)
        cells[columns["next"]] = nxt.strftime(_CELL_TIME)
        read = "; ".join(r.detail for _, r in readings)
        cells = [_CHECKED.sub("", cell).strip() for cell in cells]
        last = len(cells) - 1
        stamp = f"[checked {now.strftime('%H:%MZ')} {read}]"
        cells[last] = f"{cells[last]} {stamp}".strip()
        return "| " + " | ".join(cells) + " |"


__all__ = ["HandlerOpenWorkRoll"]
