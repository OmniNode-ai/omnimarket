# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerMacStep: the Mac steps no workflow lane has taken (OMN-19998).

``handle(request: ModelMacStepRequest) -> ModelMacStepResult``.

The lab-fill send gate writes one STATUS row (``kind=mac-step``, ``step=<id>``) for each Mac-bound
brief it refuses. A step is open when no CLAIM carrying ``item=mac-step:<id>`` is written at or after
that row: a CLAIM takes the step, and the TERMINAL that closes the CLAIM (same lane,
``closes-CLAIM=<claim time>``) ends it, so a taken step is neither open nor lost. Open steps come
back oldest first, capped, each with a stand-alone lane brief and a stale flag past a set age. For
one id the oldest row wins. Pure: the same rows and the same time give the same result.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from omnimarket.models.mac_step.model_mac_step import (
    ModelMacStep,
    ModelMacStepRequest,
    ModelMacStepResult,
)

__all__: list[str] = ["HandlerMacStep"]

_FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*=")
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_ITEM_PREFIX = "mac-step:"


@dataclass(frozen=True)
class _Row:
    written_at: str
    step_id: str
    ticket: str
    repo: str
    terms: tuple[str, ...]
    brief_sha: str
    text: str
    command: str = ""


def _field(cells: list[str], key: str) -> str:
    prefix = f"{key}="
    return next((c.removeprefix(prefix) for c in cells if c.startswith(prefix)), "")


def _step_row(cells: list[str]) -> _Row | None:
    """The mac-step row these cells hold, or None for any other row."""
    if cells[1] != "STATUS" or _field(cells, "kind") != "mac-step":
        return None
    step_id = _field(cells, "step")
    if not step_id:
        return None
    last = cells[-1]
    return _Row(
        written_at=cells[0],
        step_id=step_id,
        ticket=_field(cells, "ticket"),
        repo=_field(cells, "repo"),
        terms=tuple(t for t in _field(cells, "terms").split(",") if t),
        brief_sha=_field(cells, "brief-sha"),
        text="" if _FIELD.match(last) else last,
        command=_field(cells, "command"),
    )


def _age_s(now: str, written_at: str) -> int:
    try:
        then = datetime.strptime(written_at, _TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return 0
    return max(
        0,
        int(
            (
                datetime.strptime(now, _TIME_FORMAT).replace(tzinfo=UTC) - then
            ).total_seconds()
        ),
    )


def _lane_brief(row: _Row) -> str:
    """A brief a workflow lane can start from with nothing else: the step, its ticket and the closing rule."""
    lines = [f"Do this step: {row.text or '(the row carries no step text)'}"]
    lines.append(f"Ticket: {row.ticket}")
    if row.repo:
        lines.append(f"Repo: {row.repo}")
    if row.terms:
        lines.append(f"Named in the step: {', '.join(row.terms)}")
    lines.append(f"Step id: {row.step_id} (brief sha {row.brief_sha})")
    lines.append(
        f"Closing rule: before the first write, append a CLAIM row carrying item={_ITEM_PREFIX}{row.step_id}; "
        "when the step is done, append a TERMINAL row of the same lane carrying "
        "closes-CLAIM=<the CLAIM row's time cell>. The step leaves the open list when the CLAIM is written."
    )
    return "\n".join(lines)


class HandlerMacStep:
    """Return the open Mac steps from ledger rows, oldest first, capped."""

    def handle(self, request: ModelMacStepRequest) -> ModelMacStepResult:
        oldest: dict[str, _Row] = {}
        claim_times: dict[str, list[str]] = {}
        for line in request.ledger_lines:
            cells = [c.strip() for c in line.split("|")]
            if len(cells) < 2:
                continue
            if cells[1] == "CLAIM":
                item = _field(cells, "item")
                if item.startswith(_ITEM_PREFIX):
                    claim_times.setdefault(item.removeprefix(_ITEM_PREFIX), []).append(
                        cells[0]
                    )
            elif (row := _step_row(cells)) is not None:
                held = oldest.get(row.step_id)
                if held is None or row.written_at < held.written_at:
                    oldest[row.step_id] = row
        open_rows = sorted(
            (
                row
                for row in oldest.values()
                if not any(
                    t >= row.written_at for t in claim_times.get(row.step_id, ())
                )
            ),
            key=lambda r: (r.written_at, r.step_id),
        )
        steps = tuple(
            ModelMacStep(
                step_id=row.step_id,
                ticket=row.ticket,
                repo=row.repo,
                terms=row.terms,
                brief_sha=row.brief_sha,
                text=row.text,
                written_at=row.written_at,
                age_s=age,
                stale=age >= request.stale_after_s,
                lane_brief=_lane_brief(row),
                command=row.command,
            )
            for row in open_rows[: request.limit]
            for age in (_age_s(request.now, row.written_at),)
        )
        return ModelMacStepResult(
            open_steps=steps,
            open_count=len(open_rows),
            capped=len(open_rows) > len(steps),
        )
