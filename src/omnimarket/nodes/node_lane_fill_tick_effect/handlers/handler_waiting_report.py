# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which lines a fill pass tells its parent lane about, as one MSG row, once per line and reason (OMN-28116).

A line the pass closes is written to the queue's store as it closes, so a pass cut before its report leaves it for the
next one. Each start that left its line placed is kept with what it answered, and a line closed as never started says
those answers. The reported keys and the closed lines not yet reported are one document of the store.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from threading import Lock
from uuid import NAMESPACE_URL, uuid5

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLaneQueueLine,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    EXIT_DUPLICATE_LANE,
    EXIT_PLACED,
    EXIT_REFUSED,
    refusal_text,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LOADED_AT_PREFIX,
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
    ProtocolReportQueue,
)

_REASON_CHARS = 120
#: The queue store's rows of this report; no lane name starts with ``@``.
_STATE_KEY = "@waiting-report"
_ANSWERS_PREFIX = "@start-answers:"
_SENT_KEPT = 2000
_ANSWERS_KEPT = 4
#: One start's answer is cut here, so two of them fit in the report's reason.
_ANSWER_CHARS = 32
_NEVER_STARTED = re.compile(r"never-started after (\d+) sends")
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


def _answer(code: int, output: str) -> str:
    """One start's answer in a few words: its exit code, the runner's verdict and the host it named."""
    text = refusal_text(output).removeprefix("onex-remote-lane: ")
    word = text.partition(" ")[0]
    if word in ("PLACED", "PLACING"):
        host = re.search(r"\bhost=([\w.-]+)", text)
        text = f"{word} host={host[1]}" if host else word
    return f"exit={code} {text or 'with no output'}"[:_ANSWER_CHARS]


def _age(queue: ProtocolReportQueue, lane: str, now: datetime) -> int | None:
    loaded = queue.document(LOADED_AT_PREFIX + lane)
    if not loaded:
        return None
    return int((now - datetime.fromisoformat(loaded)).total_seconds())


class HandlerWaitingReport:
    """``handle`` is pure: the lines read in, one MSG row out. The other methods read and write the queue's store."""

    #: Lines close from the launch step's threads, and each one rewrites the report's one document.
    _lock = Lock()

    def answered(
        self,
        queue: ProtocolReportQueue,
        line: ModelLaneQueueLine,
        answer: tuple[int, str] | None,
        now: datetime,
    ) -> None:
        """Keep what a start answered, when its answer leaves the line placed; a failure never stops the pass."""
        if answer is None:
            return
        code, output = answer
        # The answers ``judge`` reads as placed: any other one puts the line back or ends it, and is no send of it.
        if not (
            code in (EXIT_PLACED, EXIT_DUPLICATE_LANE)
            or (code == EXIT_REFUSED and "PLACING lane=" in output)
        ):
            return
        try:
            key = _ANSWERS_PREFIX + line.lane
            kept = json.loads(queue.document(key) or "[]")
            kept.append([now.isoformat(), _answer(code, output)])
            queue.put_document(key, json.dumps(kept[-_ANSWERS_KEPT:]))
        except Exception as exc:  # the line is already sent
            sys.stderr.write(f"lane-queue ANSWER-UNKEPT {line.lane}: {exc}\n")

    def close(
        self,
        queue: ProtocolReportQueue,
        lane: str,
        reason: str,
        now: datetime,
        *,
        prefix: str = "",
    ) -> ModelWaitingLine:
        """The line the pass closed, with its starts' answers in a never-started reason, kept for the report."""
        age_s = None
        try:
            age_s = _age(queue, lane, now)
            reason = self._with_answers(queue, lane, reason)
        except Exception as exc:  # the line is named without what could not be read
            sys.stderr.write(f"lane-queue ANSWERS-UNREAD {lane}: {exc}\n")
        line = ModelWaitingLine(lane=lane, reason=f"{prefix}{reason}", age_s=age_s)
        try:
            with self._lock:
                state = json.loads(queue.document(_STATE_KEY) or "{}")
                state.setdefault("unsent", []).append(line.model_dump(mode="json"))
                queue.put_document(_STATE_KEY, json.dumps(state))
        except Exception as exc:  # the pass still holds the line in memory
            sys.stderr.write(f"lane-queue CLOSED-UNKEPT {lane}: {exc}\n")
        return line

    def _with_answers(self, queue: ProtocolReportQueue, lane: str, reason: str) -> str:
        """A never-started reason with what each of its sends answered, on the queue's row too."""
        never = _NEVER_STARTED.match(reason)
        if never is None:
            return reason
        loaded = queue.document(LOADED_AT_PREFIX + lane)
        since = datetime.fromisoformat(loaded) if loaded else None
        said = [
            words
            for at, words in json.loads(queue.document(_ANSWERS_PREFIX + lane) or "[]")
            if since is None or datetime.fromisoformat(at) >= since
        ][-int(never[1]) :]
        answers = ", ".join(said) or "not recorded"
        told = f"{never[0]}; starts answered {answers}{reason[never.end() :]}"
        holder = str((queue.row(lane) or {}).get("holder", ""))
        queue.retire(lane, holder, told)
        return told

    def closed(self, queue: ProtocolReportQueue) -> tuple[ModelWaitingLine, ...]:
        """The closed lines no report has taken yet, those of a pass that was cut among them."""
        state = json.loads(queue.document(_STATE_KEY) or "{}")
        return tuple(
            ModelWaitingLine.model_validate(each) for each in state.get("unsent", [])
        )

    def sent(self, queue: ProtocolReportQueue) -> tuple[str, ...]:
        return tuple(json.loads(queue.document(_STATE_KEY) or "{}").get("sent", []))

    def keep(
        self,
        queue: ProtocolReportQueue,
        keys: Sequence[str],
        closed: Sequence[ModelWaitingLine],
    ) -> None:
        """Store the reported ``keys`` and the ``closed`` lines a later pass still has to report."""
        sent = [*self.sent(queue), *keys][-_SENT_KEPT:]
        unsent = {
            line_key(line): line.model_dump(mode="json")
            for line in closed
            if line_key(line) not in sent
        }
        queue.put_document(
            _STATE_KEY, json.dumps({"sent": sent, "unsent": list(unsent.values())})
        )

    def waiting(
        self,
        queue: ProtocolReportQueue,
        result: ModelLaneFillTickResult,
        now: datetime,
        *,
        every: bool,
    ) -> tuple[ModelWaitingLine, ...]:
        """The P0 lines still waiting after the pass, or with ``every`` all of them, each with why."""
        said = dict(each.partition(": ")[::2] for each in result.p0_unplaced)
        fallback = (
            f"{result.refusal.kind.value}: {result.refusal.detail}"
            if result.refusal
            else result.shortfall or "not tried by this pass"
        )
        rows = queue.rows()
        lines = []
        for lane in queue.pending(rows):
            p0 = queue.is_p0(lane)
            if not (p0 or every):
                continue
            reason = said.get(lane) or str(rows[lane].get("reason", "")) or fallback
            lines.append(
                ModelWaitingLine(
                    lane=lane, reason=reason, age_s=_age(queue, lane, now), p0=p0
                )
            )
        return tuple(lines)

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
        if not new:
            return ModelWaitingReportPlan()
        stamp = request.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        first = request.first_placement_after_s
        spent = (
            f"first_placement_after_s={first}"
            if first is not None
            else f"first_placement_after_s=not-started | spent_s={request.spent_s}"
        )
        named = "; ".join(
            f"{line.lane} age={'unknown' if line.age_s is None else f'{line.age_s}s'} reason={_said(line.reason)}"
            for line in new.values()
        )
        return ModelWaitingReportPlan(
            row=(
                f"{stamp} | MSG | from={request.sender} | to={request.parent} "
                f"| id={stamp}-{request.sender} | {spent} | waiting report: {named}"
            ),
            request_id=str(
                uuid5(NAMESPACE_URL, "onex:fill-waiting:" + "\n".join(sorted(new)))
            ),
            keys=tuple(new),
            lanes=tuple(line.lane for line in new.values()),
        )


__all__ = ["HandlerWaitingReport", "line_key"]
