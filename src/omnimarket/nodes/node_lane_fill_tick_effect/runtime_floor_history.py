# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the floor step knows of earlier jobs: how they ended, and the criterion text they read (OMN-28285).

The ledger's TERMINAL rows say how a lane's job ended. The criterion text it read is the fingerprint the floor step
recorded when it stored the line, else the stored line's own quote while the line has not been loaded again since. A
text that cannot be told is left empty, and the backfill then derives the line.
"""

from __future__ import annotations

import json
import shlex
import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from omnimarket.models.queue_backfill import (
    ModelEndedJob,
    criteria_fingerprint,
    quoted_criteria,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LOADED_AT_PREFIX,
    LaneQueueInputError,
    _AnswerTooLargeError,
    _ask,
    _brief_of,
    _cells,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_ended_job import (
    HandlerEndedJob,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_ended_job import (
    ModelEndedJobRows,
)

#: The queue document that keeps, per line name, ``[stamp, fingerprint]`` of each load by the floor step.
READ_PREFIX = "@criteria-read/"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_ENDED_JOB_HANDLER = HandlerEndedJob()

#: ``(since, seconds left) -> raw TERMINAL rows``.
JobHistoryReader = Callable[[datetime, float], Sequence[str]]


def ledger_history_reader(
    config: Mapping[str, Any],
    environ: Mapping[str, str],
    kinds: tuple[str, ...] = ("TERMINAL",),
) -> JobHistoryReader:
    """The rows of ``kinds`` since a time, read over the bus with the lane rows' own command, page by page."""

    def read(since: datetime, left_s: float, /) -> Sequence[str]:
        rows_config = config["lane_rows"]
        command = shlex.split(environ.get(str(rows_config["command_env"]), ""))
        if not command:
            raise LaneQueueInputError(
                f"job-history: {rows_config['command_env']} is not set"
            )
        # ``left_s`` bounds the whole read, not each page of it.
        ends = time.monotonic() + left_s
        argv = [*command, *map(str, rows_config["command_args"])]
        query: dict[str, Any] = {
            "query": "rows",
            "kinds": list(kinds),
            "since": since.astimezone(UTC).strftime(_STAMP),
            "lines_only": True,
        }
        page_size = int(rows_config["row_limit"])
        lines: list[str] = []
        cursor: str | None = None
        while True:
            seconds = int(min(ends - time.monotonic(), rows_config["timeout_seconds"]))
            if seconds < 1:
                raise LaneQueueInputError("job-history: no time is left to read")
            asked = {**rows_config, "timeout_seconds": seconds}
            paged = {**query, "page_size": page_size}
            if cursor:
                paged["cursor"] = cursor
            try:
                answer = _ask(asked, argv, paged)
            except _AnswerTooLargeError as exc:
                if exc.over_rows or page_size <= 1:
                    raise
                page_size = max(1, min(exc.offered or page_size // 2, page_size - 1))
                continue
            lines.extend(answer["lines"])
            cursor = answer.get("next_cursor")
            if not cursor:
                return lines

    return read


def record_read(
    queue: HandlerFloorFillWorkQueue, lane: str, ticket: str, brief: str, at: str
) -> None:
    """Keep the criterion text a stored line carries, so its job's text is known after a later load."""
    fingerprint = criteria_fingerprint(quoted_criteria(ticket, brief))
    kept = json.loads(queue.document(READ_PREFIX + lane) or "[]")
    queue.put_document(READ_PREFIX + lane, json.dumps([*kept, [at, fingerprint]]))


def _read_fingerprint(
    queue: HandlerFloorFillWorkQueue,
    lane: str,
    ticket: str,
    ended_at: str,
    loaded: str,
    kept: Sequence[Sequence[str]],
) -> str:
    before = [(at, fingerprint) for at, fingerprint in kept if at <= ended_at]
    at, fingerprint = max(before, default=("", ""))
    # A load newer than the record and older than the job is the text the job read.
    if loaded and at < loaded <= ended_at:
        return criteria_fingerprint(quoted_criteria(ticket, _brief_of(queue, lane)))
    return str(fingerprint)


def ended_jobs(
    lines: Sequence[str], queue: HandlerFloorFillWorkQueue, one_job_s: int
) -> dict[str, tuple[ModelEndedJob, ...]]:
    """Each ticket's two newest ended jobs under each line name; rows ``one_job_s`` apart or less are one job."""
    rows: defaultdict[tuple[str, str], list[tuple[datetime, dict[str, str]]]]
    rows = defaultdict(list)
    for line in lines:
        cells = {**_cells({"raw_row": line}), "raw_row": line}
        try:
            at = datetime.strptime(line.split(" | ", 1)[0].strip(), _STAMP)
        except ValueError:
            continue
        for ticket in cells.get("ticket", "").split(","):
            if ticket.strip() and cells.get("lane", "").startswith("q-"):
                rows[(ticket.strip(), cells["lane"])].append((at, cells))

    found: defaultdict[str, list[ModelEndedJob]] = defaultdict(list)
    for (ticket, lane), each in rows.items():
        jobs: list[list[tuple[datetime, dict[str, str]]]] = []
        for at, cells in sorted(each, key=lambda r: r[0]):
            if jobs and at - jobs[-1][-1][0] <= timedelta(seconds=one_job_s):
                jobs[-1].append((at, cells))
            else:
                jobs.append([(at, cells)])
        # Read once: the interval check and the text of a job come from the same history.
        loaded = queue.document(LOADED_AT_PREFIX + lane) or ""
        kept = json.loads(queue.document(READ_PREFIX + lane) or "[]")
        for job in jobs[-2:]:
            ended_at = job[-1][0].strftime(_STAMP)
            reading = _ENDED_JOB_HANDLER.handle(
                ModelEndedJobRows(
                    rows=tuple(cells for _, cells in job),
                    loads=tuple((at, text) for at, text in kept),
                    newest_load=loaded,
                )
            )
            found[ticket].append(
                ModelEndedJob(
                    lane=lane,
                    ended_at=ended_at,
                    changed_nothing=reading.changed_nothing,
                    needs_split=reading.needs_split,
                    criteria_fingerprint=_read_fingerprint(
                        queue, lane, ticket, ended_at, loaded, kept
                    ),
                )
            )
    return {ticket: tuple(jobs) for ticket, jobs in found.items()}


__all__ = [
    "READ_PREFIX",
    "JobHistoryReader",
    "ended_jobs",
    "ledger_history_reader",
    "record_read",
]
