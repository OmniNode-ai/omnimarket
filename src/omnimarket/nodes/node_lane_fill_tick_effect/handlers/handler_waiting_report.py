# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which lines a fill pass tells its parent lane about, as one MSG row, once per line and reason (OMN-28116)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, uuid5

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    FloorFillQueue,
    ModelHolding,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_fill_tick import (
    ModelLaneFillTickResult,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_waiting_report import (
    ModelWaitingLine,
    ModelWaitingReportPlan,
    ModelWaitingReportRequest,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    ProtocolRowBatch,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
        LedgerRowBatch,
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

    @staticmethod
    def tell_pages(
        pending: list[dict[str, Any]],
        append: Callable[[str, str], str],
        save: Callable[[list[dict[str, Any]]], None],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        failure = ""
        for report in pending:
            for page in list(report["pages"]):
                row, request_id = page
                reason = append(row, request_id)
                if reason == "":
                    report["pages"].remove(page)
                    save(pending)
                elif failure == "":
                    failure = reason
        done = [report for report in pending if not report["pages"]]
        left = [report for report in pending if report["pages"]]
        return done, left, failure

    @staticmethod
    def settle_report(
        state: dict[str, Any],
        done: list[dict[str, Any]],
        left: list[dict[str, Any]],
        kept: int,
    ) -> dict[str, Any]:
        sent: list[Any] = list(state.get("sent") or [])
        for report in done:
            sent.extend(report.get("keys") or [])
        if kept <= 0:
            sent = []
        elif len(sent) > kept:
            sent = sent[-kept:]
        if done:
            held = list(done[-1].get("held_keys") or [])
        else:
            held = list(state.get("held") or [])
        return {
            "sent": sent,
            "held": held,
            "unsent": list(state.get("unsent") or []),
            "pending": left,
        }


class WaitingLineReads:
    """The waiting and held lines of one pass, read from its queue."""

    _queue: FloorFillQueue
    _now: Callable[[], datetime]
    _holding: tuple[ModelHolding, ...]
    _config: Mapping[str, Any]
    _env: Mapping[str, str]
    closed_send: Callable[[str, str, str], None]
    closing: Callable[..., Callable[[str, str, str], None]]

    def row_batch(self) -> LedgerRowBatch:
        """The pass's status rows; an owed row is cleared once the ledger accepted it."""
        from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
            LedgerRowBatch,
            clear_told,
        )

        return LedgerRowBatch(
            self._config,
            self._env,
            self._now,
            on_accepted=clear_told(self._queue),
        )

    def send_hooks(self, batch: ProtocolRowBatch) -> dict[str, Any]:
        """How the pass's plan step reads each sent line, and where its status rows, closed sends and holds go."""
        from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
            stored_reader,
        )

        return {
            "send_reader": stored_reader(self._queue),
            "on_transition": batch.extend_one,
            "on_send_closed": self.closed_send,
            "on_holding": self.holding,
            "on_queue_ended": self.closing(batch.ended(), "queue-ended: "),
        }

    def read_sends(self, deadline: datetime, dry_run: bool) -> None:
        """The reading step of this pass, run after its placements and ended by ``deadline``."""
        from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
            read_step,
        )

        if dry_run:
            return
        read_step(
            self._queue,
            config=self._config["lane_rows"],
            environ=self._env,
            now=self._now,
            deadline=deadline,
        )

    def holding(self, lines: Sequence[ModelHolding]) -> None:
        """Every line the pass is about to hold, told before the first of them is written."""
        self._holding = tuple(lines)

    def _age(self, lane: str) -> int | None:
        from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
            LOADED_AT_PREFIX,
        )

        loaded = self._queue.document(LOADED_AT_PREFIX + lane)
        if not loaded:
            return None
        return int((self._now() - datetime.fromisoformat(loaded)).total_seconds())

    def _waiting(
        self, result: ModelLaneFillTickResult, *, every: bool
    ) -> tuple[ModelWaitingLine, ...]:
        said = dict(each.partition(": ")[::2] for each in result.p0_unplaced)
        fallback = (
            f"{result.refusal.kind.value}: {result.refusal.detail}"
            if result.refusal
            else result.shortfall or "not tried by this pass"
        )
        rows = self._queue.rows()
        lines = []
        for lane in self._queue.pending(rows):
            if self._queue.unresolved(rows[lane]) and rows[lane].get("held_reason"):
                continue
            p0 = self._queue.is_p0(lane)
            if not (p0 or every):
                continue
            reason = said.get(lane) or str(rows[lane].get("reason", "")) or fallback
            lines.append(
                ModelWaitingLine(lane=lane, reason=reason, age_s=self._age(lane), p0=p0)
            )
        return tuple(lines)

    def _held(self) -> tuple[ModelWaitingLine, ...]:
        """The lines held on an open send, oldest first; the age is the send's. A line the pass judged held counts
        also when its write did not land."""
        found: dict[str, tuple[int, str, datetime]] = {
            each.lane: (each.send_no, each.reason, each.sent_at)
            for each in self._holding
        }
        rows = self._queue.rows()
        for lane, row in rows.items():
            if self._queue.unresolved(row) and row.get("held_reason"):
                found[lane] = (
                    int(row.get("send_no", 0)),
                    str(row["held_reason"]),
                    datetime.fromisoformat(str(row["started_at"])),
                )
            elif lane in found and not self._queue.unresolved(row):
                del found[lane]
        lines = (
            ModelWaitingLine(
                lane=lane,
                reason=reason,
                age_s=int((self._now() - began).total_seconds()),
                send_no=send_no,
            )
            for lane, (send_no, reason, began) in found.items()
        )
        return tuple(sorted(lines, key=lambda line: -(line.age_s or 0)))

    @staticmethod
    def _told_or_pending(
        stored: Mapping[str, Any],
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The line keys and held keys no further report names: those told, and those on a page still to be accepted."""
        sent: list[str] = list(stored.get("sent", []))
        held: list[str] = list(stored.get("held", []))
        for report in stored.get("pending", []):
            sent += report["keys"]
            held += report["held_keys"]
        return tuple(sent), tuple(held)

    def _tell(
        self,
        stored: Mapping[str, Any],
        plan: ModelWaitingReportPlan,
        append: Callable[[str, str], str],
        *,
        key: str,
        kept: int,
    ) -> tuple[tuple[str, ...], str]:
        """Freeze the pages of a new report, then send every page not yet accepted. Its rows and request ids are stored
        before the first append, so a later pass sends the same bytes."""
        pending = list(stored.get("pending", []))
        state = dict(stored)
        if plan.row:
            pending.append(
                {
                    "pages": [
                        [plan.row, plan.request_id],
                        *(list(page) for page in plan.more),
                    ],
                    "keys": list(plan.keys),
                    "held_keys": list(plan.held_keys),
                    "lanes": list(plan.lanes),
                }
            )
            # The closed lines are on the frozen pages now.
            state["unsent"] = []
        if not pending:
            return (), ""

        def save(reports: list[dict[str, Any]]) -> None:
            document = json.dumps({**state, "pending": reports})
            self._queue.put_document(key, document)

        save(pending)
        done, left, failed = HandlerWaitingReport.tell_pages(pending, append, save)
        settled = HandlerWaitingReport.settle_report(state, done, left, kept)
        self._queue.put_document(key, json.dumps(settled))
        lanes = tuple(lane for report in done for lane in report["lanes"])
        return (() if failed else lanes), failed


__all__ = ["HandlerWaitingReport", "WaitingLineReads", "line_key"]
