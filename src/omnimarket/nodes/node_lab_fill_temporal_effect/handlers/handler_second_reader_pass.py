# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the second-reader lines (OMN-27838): read the rows, ask which of them ask, load the lines.

The ledger reads and the queue load are the runtime's own, handed over in the request. A dry pass counts every eligible
head and loads and settles nothing.
"""

from __future__ import annotations

import functools
import json
import shlex
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_second_reader_lines import (
    head_accepted,
    second_reader_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    head_delivers_reader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderAskedRequest,
    ModelSecondReaderDraft,
    ModelSecondReaderLine,
    ModelSecondReaderPassRequest,
    ModelSecondReaderPassResult,
    ModelSecondReaderReadyEndings,
    ModelSecondReaderRequest,
    ModelSecondReaderRow,
)


def _cell(row: dict[str, Any], name: str) -> str:
    for part in str(row["raw_row"]).split(" | "):
        key, found, value = part.strip().partition("=")
        if found and key == name:
            return value
    return ""


def _ready_ending_rows(
    request: ModelSecondReaderPassRequest,
    argv: list[str],
    since: datetime,
    endings: ModelSecondReaderReadyEndings,
    waiting: set[str],
) -> tuple[list[dict[str, Any]], str]:
    """The TERMINAL rows that name a head, and every CLAIM and TERMINAL of each lane whose one names a waiting draft;
    the second value says why an ending may not ask, where either read is not whole."""
    rows_config, until = request.config["lane_rows"], request.lanes_window[1]
    omitted: list[str] = []
    ended: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    try:
        ended = request.read_rows(
            rows_config,
            argv,
            since,
            until,
            ("TERMINAL",),
            endings.endings_term,
            (),
            omitted,
        )
        lanes = sorted(
            {
                str(row["row_lane"])
                for row in ended
                if _cell(row, "pr").rpartition("/")[2] in waiting
            }
        )
        if lanes:
            history = request.read_rows(
                rows_config,
                argv,
                since,
                until,
                ("CLAIM", "TERMINAL"),
                "lane=",
                lanes,
                omitted,
            )
    except request.read_error as exc:
        return ended, f"ready endings not read: {exc}"
    incomplete = "ready endings ask nothing: the ledger history is incomplete"
    return [*ended, *history], incomplete if omitted else ""


class HandlerSecondReaderPass:
    """One line for each draft whose lane asked for a second reader or ended READY, once per head."""

    def handle(
        self, request: ModelSecondReaderPassRequest
    ) -> ModelSecondReaderPassResult:
        config, queue, env = request.config, request.queue, request.env
        declared, state = config["second_reader_lines"], config["pr_state"]
        clone_root = Path(str(state["clone_root"]))
        timeout = int(state["git_timeout_seconds"])
        rows_config = config["lane_rows"]
        argv = [
            *shlex.split(env.get(str(rows_config["command_env"]), "")),
            *map(str, rows_config["command_args"]),
        ]
        lanes_since, until = request.lanes_window
        watcher = env.get(request.watcher_env, "").strip() or str(
            state["watcher_state"]
        )
        prs = json.loads(Path(watcher).read_text(encoding="utf-8"))["prs"]
        drafts = {
            pr: ModelSecondReaderDraft.model_validate(record.get("facts") or {})
            for pr, record in prs.items()
        }
        waiting = {
            pr for pr, d in drafts.items() if d.draft and d.state.upper() == "OPEN"
        }
        # No open draft, no one can be waiting: the ledger is not read.
        if not waiting:
            return ModelSecondReaderPassResult()
        limits = request.read_limits(
            str(declared["limits_overlay"]), env, store=request.limits_store
        )
        since = until - timedelta(seconds=limits.lookback_seconds)
        phrase = str(declared["phrase"])
        worded = request.read_rows(
            rows_config,
            argv,
            since,
            until,
            ("MSG", "TERMINAL"),
            str(declared["term"]),
        )
        endings = ModelSecondReaderReadyEndings.model_validate(
            declared["ready_endings"]
        )
        ended, incomplete = _ready_ending_rows(request, argv, since, endings, waiting)
        decided = request.decide(
            ModelSecondReaderAskedRequest(
                rows=tuple(
                    ModelSecondReaderRow.model_validate(row)
                    for row in (*worded, *ended)
                ),
                phrase=phrase,
                # Part of a history binds nothing: its rows may still withdraw, and no ending asks.
                ready_endings=endings.model_copy(update={"cells_ask": not incomplete}),
                covers_from=since,
            )
        )

        @functools.cache
        def claims() -> tuple[tuple[str, str, datetime], ...]:
            return tuple(
                (str(row["row_lane"]), _cell(row, "pr"), request.row_time(row))
                for row in request.read_rows(
                    rows_config, argv, lanes_since, until, ("CLAIM",), "pr="
                )
            )

        def queued(pr: str) -> str:
            for lane, row in queue.rows().items():
                if row.get("state") in request.ended_states:
                    continue
                cells = (queue.document(lane) or "").split("\t")
                if len(cells) > 4 and cells[4] == pr:
                    return str(lane)
            return ""

        def held(pr: str, asker: str) -> str:
            if any(claim.lane == asker for claim in request.lanes.open_claims):
                return asker
            for lane, named, at in claims():
                ended_at = request.lanes.terminal_at.get(lane)
                if named.rpartition("/")[2] == pr and (
                    ended_at is None or ended_at < at
                ):
                    return lane
            return queued(pr)

        most = limits.max_lines_per_pass
        if request.free_places is not None:
            most = min(most, request.free_places)
        bound = len(drafts) if request.dry_run else most
        read_delivers = head_delivers_reader(env, clone_root, timeout, watcher)
        accepted = head_accepted(clone_root, timeout)

        def later(change: str) -> bool:
            title = drafts.get(change, ModelSecondReaderDraft()).title.lower()
            return not any(term.lower() in title for term in request.first_terms)

        lines: list[ModelSecondReaderLine] = []
        unread: list[str] = []
        # The first terms' changes, then the rest; the line read keeps the oldest request first inside each.
        for group in (False, True):
            result = second_reader_lines(
                ModelSecondReaderRequest(
                    rows=tuple(
                        row
                        for change, row in decided.asking.items()
                        if later(change) is group
                    ),
                    drafts=drafts,
                    read_at=request.now(),
                    max_lines=bound - len(lines),
                    phrase=phrase,
                    line_host=str(declared["line_host"]),
                ),
                read_delivers,
                accepted,
                held=held,
                settled=lambda key: (
                    queue.document(request.settled_prefix + key) is not None
                ),
            )
            lines += result.lines
            unread += result.unread
        unread += [
            f"{pr}: {why}"
            for pr, why in decided.unbound.items()
            if pr in waiting and pr not in decided.asking
        ]
        if incomplete:
            unread.append(incomplete)
        eligible = len(lines)
        counted = ModelSecondReaderPassResult(
            unread=tuple(unread),
            eligible=eligible,
            would_load=min(eligible, limits.max_lines_per_pass),
        )
        if request.dry_run or not lines:
            return counted
        answer, refused = request.load(
            config,
            queue,
            env,
            request.now,
            "".join(f"{each.raw}\n" for each in lines),
        )
        for each_refused in refused:
            sys.stderr.write(
                f"lane-queue SECOND-READER-REFUSED {each_refused.reason}\n"
            )
        sys.stderr.write(
            f"lane-queue SECOND-READER added {answer['added']}, refused {len(refused)}\n"
        )
        # A refused line has its own ledger row; it is settled too, so a head is answered once.
        for line in lines:
            queue.put_document(request.settled_prefix + line.key, line.lane)
        return counted


__all__ = ["HandlerSecondReaderPass"]
