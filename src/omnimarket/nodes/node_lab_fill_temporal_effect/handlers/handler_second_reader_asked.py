# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which ledger rows ask for a second reader of a draft (OMN-27838).

Two kinds of row ask. A MSG or TERMINAL that carries the request words asks, with or without a CLAIM, as ``asked`` reads
it. A writer's TERMINAL that carries ``pr=``, ``head=`` and only READY result cells asks too, once it is bound to the
writer's own CLAIM of new or continued work; it is handed on as the same row with the words appended. A NOT-READY ending
of the same head withdraws the standing request. The newest request of a change wins. A CLAIM never asks. A head a
reader gave a verdict on, accepted or refused, asks no more, whoever asks. Pure.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime

from omnimarket.enums.enum_closing_refusal import EnumClosingRefusal
from omnimarket.models.model_closing_row import ModelClaimStart, ModelClosingFacts
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_second_reader_lines import (
    asked,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderAskedRequest,
    ModelSecondReaderAskedResult,
    ModelSecondReaderReadyEndings,
    ModelSecondReaderRow,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.handlers.closing_rows import (
    decide_closing_row,
)

_PR_CELL = re.compile(r"(?:[\w.-]+/)?([A-Za-z][\w.-]*#\d+)")
_HEAD_CELL = re.compile(r"[0-9a-f]{7,40}")
_TICKET = re.compile(r"OMN-\d+")
_CLAIM_NAME_CELLS = ("closes-CLAIM", "closes-claim", "closes")


class _Row:
    """A ledger row: its stamp, type, cells (the first of a name wins) and every name of the CLAIM it closes."""

    def __init__(
        self, row: ModelSecondReaderRow, result_cells: tuple[str, ...]
    ) -> None:
        self.row = row
        parts = row.raw_row.strip().split(" | ")
        self.stamp, self.kind = parts[0], parts[1] if len(parts) > 1 else ""
        self.cells: dict[str, str] = {}
        self.results: list[str] = []
        names: list[str] = []
        for part in parts[2:]:
            key, found, value = part.strip().partition("=")
            if found and " " not in key:
                self.cells.setdefault(key, value.strip())
                # Repeated result cells must agree before the row can ask.
                if key in result_cells:
                    self.results.append((value.split() or [""])[0])
                if key in _CLAIM_NAME_CELLS:
                    names.append(value.strip())
        self.names = tuple(names)
        self.lane = self.cells.get("lane") or self.cells.get("from", "") or row.row_lane
        listed = self.cells.get("tickets") or self.cells.get("ticket", "")
        self.tickets = frozenset(
            t for t in (c.strip() for c in listed.split(",")) if _TICKET.fullmatch(t)
        )

    def covers(self, pr: str) -> bool:
        """A writer may open a new draft. A continuation must name the draft it worked on."""
        named = self.cells.get("pr", "")
        return named in ("", "-") or any(
            part.strip().rpartition("/")[2] == pr for part in named.split(",")
        )

    def order(self) -> tuple[str, int]:
        """A CLAIM goes before an ending of its own second, so the two can bind."""
        return self.stamp, 0 if self.kind == "CLAIM" else 1

    def at(self) -> datetime:
        return datetime.strptime(self.stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _bound(rows: list[_Row], covers_from: datetime) -> dict[int, _Row]:
    """The CLAIM each TERMINAL ends, by the TERMINAL's place; no CLAIM is used twice."""
    starts: dict[str, list[ModelClaimStart]] = defaultdict(list)
    ends: dict[int, _Row] = {}
    for index, row in enumerate(rows):
        run = row.cells.get("run", "")
        if row.kind == "CLAIM" and row.tickets:
            starts[row.lane].append(
                ModelClaimStart(row=index, at=row.at(), tickets=row.tickets, run=run)
            )
        elif row.kind == "TERMINAL":
            facts = ModelClosingFacts(
                at=row.at(),
                lane=row.lane,
                tickets=row.tickets,
                run=run,
                names=row.names,
            )
            verdict = decide_closing_row(facts, starts[row.lane], covers_from)
            if not isinstance(verdict, EnumClosingRefusal):
                ends[index] = rows[verdict.row]
                starts[row.lane][starts[row.lane].index(verdict)] = verdict.model_copy(
                    update={"closed": True}
                )
    return ends


def _reader(
    lane: str, claim: _Row | None, endings: ModelSecondReaderReadyEndings
) -> bool:
    """A reader by its CLAIM's work kind, by its name, or by a name shape that counts only when its CLAIM names a pull request."""
    if claim is not None and claim.cells.get("work-kind") in endings.reader_work_kinds:
        return True
    if any(re.search(shape, lane) for shape in endings.reader_lane_patterns):
        return True
    if claim is not None and claim.cells.get("pr", "") not in ("", "-"):
        return any(
            re.search(shape, lane) for shape in endings.claim_named_reader_lane_patterns
        )
    return False


def _readers_answers(
    pr: str, head: str, verdict: str, words: tuple[str, ...]
) -> tuple[tuple[str, str], ...] | None:
    """The changes a reader's ending answered, each as (change, head); None where the ending carries no verdict.

    ``pr`` and ``head`` are comma lists that belong together by place, ``verdict`` is one word or a comma list of
    ``number:word``. Blanks around every part are dropped.
    1. A blank verdict gives None.
    2. A part of ``pr`` counts when it fully matches ``_PR_CELL``; its change is group 1, without an owner. A part of
       ``head`` counts when it fully matches ``_HEAD_CELL``. Lists of different length, one part that does not
       count, or a change named twice give ().
    3. A word answers when its lower-case form is in ``words``. Every other word answers nothing.
    4. A verdict without a colon is the word of every change.
    5. A verdict with a colon is read part by part. ``9826:refused`` and ``omnimarket#9826:refused`` both speak for
       the changes whose number after ``#`` is 9826; the word stands after the last colon. A part without a colon
       speaks for none. A change for which no part speaks, or for which two parts give different lower-case words, is
       left out.
    6. The answered changes come back in the order of ``pr``, each once.
    """
    if not verdict.strip():
        return None
    pr_parts = [part.strip() for part in pr.split(",")]
    head_parts = [part.strip() for part in head.split(",")]
    if len(pr_parts) != len(head_parts):
        return ()
    changes: list[str] = []
    for part in pr_parts:
        match = _PR_CELL.fullmatch(part)
        if match is None:
            return ()
        changes.append(match.group(1))
    if any(_HEAD_CELL.fullmatch(part) is None for part in head_parts):
        return ()
    if len(set(changes)) != len(changes):
        return ()
    pairs = list(zip(changes, head_parts, strict=True))
    if ":" not in verdict:
        word = verdict.strip().lower()
        return tuple(pairs) if word in words else ()
    spoken: dict[str, list[str]] = {change: [] for change in changes}
    for part in verdict.split(","):
        part = part.strip()
        if ":" not in part:
            continue
        before, _, after = part.rpartition(":")
        number = before.rpartition("#")[2].strip()
        word = after.strip().lower()
        for change in changes:
            if change.rpartition("#")[2] == number:
                spoken[change].append(word)
    return tuple(
        pair
        for pair in pairs
        if spoken[pair[0]]
        and len(set(spoken[pair[0]])) == 1
        and spoken[pair[0]][0] in words
    )


def _verdict(
    row: _Row, results: list[str], endings: ModelSecondReaderReadyEndings
) -> bool:
    """Whether a reader's ending accepted or refused what it read."""
    if endings.cannot_check in results:
        return False
    if endings.ready in results or endings.not_ready in results:
        return True
    return row.cells.get("outcome", "") in endings.verdict_outcomes


def _same_head(one: str, other: str) -> bool:
    """Two head cells that name one commit; either may be abbreviated."""
    return one.startswith(other) or other.startswith(one)


def _writers_claim(claim: _Row, endings: ModelSecondReaderReadyEndings) -> bool:
    """A CLAIM of new or continued work."""
    kind = claim.cells.get("work-kind", "")
    if kind:
        return kind in endings.claim_work_kinds
    return bool(claim.cells.get(endings.claim_cell_without_work_kind))


class HandlerSecondReaderAsked:
    """The standing request of each change."""

    def handle(
        self, request: ModelSecondReaderAskedRequest
    ) -> ModelSecondReaderAskedResult:
        endings = request.ready_endings
        # One delivery read twice is one row.
        rows = sorted(
            {row.raw_row: _Row(row, endings.cells) for row in request.rows}.values(),
            key=_Row.order,
        )
        ends = _bound(rows, request.covers_from)
        asking: dict[str, ModelSecondReaderRow] = {}
        heads: dict[str, str] = {}
        unbound: dict[str, str] = {}
        answered: dict[str, list[str]] = defaultdict(list)
        for index, row in enumerate(rows):
            if row.kind not in ("MSG", "TERMINAL"):
                continue
            said = row.row
            if row.kind == "TERMINAL":
                results = row.results
                named = _PR_CELL.fullmatch(row.cells.get("pr", ""))
                head = row.cells.get("head", "")
                pr = named[1] if named and _HEAD_CELL.fullmatch(head) else ""
                claim = ends.get(index)
                answers = _readers_answers(
                    row.cells.get("pr", ""),
                    head,
                    row.cells.get(endings.verdict_cell, ""),
                    endings.verdict_words,
                )
                reader = answers is not None or _reader(row.lane, claim, endings)
                if answers is not None:
                    for change, read_head in answers:
                        answered[change].append(read_head)
                elif reader and pr and _verdict(row, results, endings):
                    answered[pr].append(head)
                if endings.not_ready in results:
                    standing = heads.get(pr, "")
                    if standing and _same_head(standing, head):
                        del asking[pr], heads[pr]
                    continue
                ready = set(results) == {endings.ready}
                if endings.cells_ask and pr and ready and not reader:
                    if claim is None or not claim.covers(pr):
                        unbound[pr] = (
                            f"a READY ending of lane {row.lane} is bound to no CLAIM"
                        )
                    elif _writers_claim(claim, endings):
                        said = said.model_copy(
                            update={"raw_row": f"{said.raw_row} | {request.phrase}"}
                        )
            for change, (head, _, _) in asked((said,), request.phrase).items():
                asking[change], heads[change] = said, head
        for change, verdicts in answered.items():
            standing = heads.get(change, "")
            if standing and any(_same_head(standing, head) for head in verdicts):
                del asking[change], heads[change]
        return ModelSecondReaderAskedResult(asking=asking, unbound=unbound)


__all__ = ["HandlerSecondReaderAsked"]
