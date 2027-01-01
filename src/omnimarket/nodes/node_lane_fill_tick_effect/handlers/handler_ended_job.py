# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one ended job's rows: whether it changed nothing and whether it needs a split."""

from __future__ import annotations

from datetime import datetime

from omnimarket.nodes.node_lane_fill_tick_effect.models.model_ended_job import (
    ModelEndedJobReading,
    ModelEndedJobRows,
)

_NONE = frozenset({"", "none", "-"})
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


class HandlerEndedJob:
    def handle(self, request: ModelEndedJobRows) -> ModelEndedJobReading:
        return ModelEndedJobReading(
            changed_nothing=self._changed_nothing(request.rows),
            needs_split=self._needs_split(request.rows)
            and self._read_one_text(request),
        )

    def _read_one_text(self, request: ModelEndedJobRows) -> bool:
        """Every row closes one and the same claim, and the line was not loaded again from then on.

        Two claims in one row, a claim that is no time or lies after the first row, a second run,
        a load while the job ran, or a last load before it with no kept text or with two
        different ones leave open what the job read.
        """
        claims: set[tuple[str, ...]] = set()
        runs: set[str] = set()
        for row in request.rows:
            named = [
                (key.strip().lower(), value.strip())
                for key, _, value in (
                    cell.partition("=") for cell in row.get("raw_row", "").split(" | ")
                )
            ]
            claims.add(tuple(value for key, value in named if key == "closes-claim"))
            runs.update(value for key, value in named if key == "run" and value)
        if len(claims) != 1 or len(runs) > 1:
            return False
        claim = claims.pop()
        if len(claim) != 1:
            return False
        first, last = (
            request.rows[n]["raw_row"].split(" | ", 1)[0].strip() for n in (0, -1)
        )
        try:
            start = datetime.strptime(claim[0], _STAMP)
            kept = [(datetime.strptime(at, _STAMP), text) for at, text in request.loads]
            times = [at for at, _ in kept]
            newest = [
                datetime.strptime(at, _STAMP) for at in (request.newest_load,) if at
            ]
            read = max((at for at in (*times, *newest) if at < start), default=None)
            texts = {text for at, text in kept if at == read}
            return (
                start <= datetime.strptime(first, _STAMP)
                and len(texts) == 1
                and all(texts)
                and not any(
                    start <= at <= datetime.strptime(last, _STAMP)
                    for at in (*times, *newest)
                )
            )
        except ValueError:
            return False

    def _changed_nothing(self, rows: tuple[dict[str, str], ...]) -> bool:
        if any(row.get("rsd-check") == "NO-CHANGE" for row in rows):
            return True
        return not any(
            row.get("outcome") == "handed-off"
            or any(row.get(key, "").lower() not in _NONE for key in ("pr", "head"))
            or row.get("handed_to", "").lower() not in _NONE
            for row in rows
        )

    def _needs_split(self, rows: tuple[dict[str, str], ...]) -> bool:
        for row in reversed(rows):
            outcome = row.get("outcome", "").strip()
            if outcome:
                return outcome == "needs-split"
        return False
