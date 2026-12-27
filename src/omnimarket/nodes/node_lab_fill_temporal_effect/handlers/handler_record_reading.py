# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reading the work record: one query's whole answer, and what the record holds of each sent line (OMN-28592).

A row read by lane name is counted for a send only when it can be tied to it: a claim as it is, an end through the
claim of the run it names, an end that names no run only while no second claim of the lane lies between, and a STATUS
row only when it reports a start that failed. A row delivered twice is one row, and nothing depends on the order the
rows come in: the newest proofs and ends of one instant are all kept, so that differing ones are seen.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_reading import (
    ModelFailedProof,
    ModelSendReading,
    ModelSentRows,
    ModelSentRowsReading,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    ModelStartEvidence,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
        SendReader,
    )


class LaneQueueInputError(Exception):
    """An input of the pass could not be read; the text names the source."""


#: The ledger node's two refusals of an answer too large to send (its byte bound, its row bound), and the limit it offers.
_OVER_BYTES = re.compile(r"against the bound of \d+ bytes")
_OVER_ROWS = re.compile(r"the read would take over \d+ rows")
_OFFERED_LIMIT = re.compile(r"set limit=(\d+)")


class _AnswerTooLargeError(LaneQueueInputError):
    """The reader refused a query for its size; a narrower one can be asked."""

    def __init__(self, message: str, said: str) -> None:
        super().__init__(message)
        found = _OFFERED_LIMIT.search(said)
        self.over_rows = _OVER_ROWS.search(said) is not None
        self.offered = int(found[1]) if found else None


#: The kind of one TERMINAL row: empty for an ordinary end, else why it ended unfinished.
EndKind = Callable[[Mapping[str, Any]], str]

NO_EVIDENCE = ModelStartEvidence(claim_at=None, end_at=None, failed_at=None)

#: Lanes named by one read; a longer list is read in parts, each part whole or held.
_LANES_A_READ = 100


class HandlerRecordReading:
    """Reads the record through the pass's read command; what cannot be read whole is never taken as an answer."""

    def handle(self, request: ModelSentRows) -> ModelSentRowsReading:
        return ModelSentRowsReading(
            reading=send_reading(
                request.sent_at, request.rows, end_kind=lambda _row: ""
            )
        )

    @staticmethod
    def stamp(moment: datetime) -> str:
        return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def ask(
        config: Mapping[str, Any],
        argv: Sequence[str],
        query: Mapping[str, Any],
        *,
        cut_ok: bool = False,
    ) -> dict[str, Any]:
        """One query's answer; an answer that is not whole refuses, unless the caller takes one cut to its limit."""
        try:
            done = subprocess.run(
                argv,
                input=json.dumps(query),
                capture_output=True,
                text=True,
                timeout=int(config["timeout_seconds"]),
                check=False,
            )
            if done.returncode != 0:
                said = (done.stderr.strip().splitlines() or ["no output"])[-1]
                message = f"lane-rows: exit={done.returncode} {said[:200]}"
                if _OVER_BYTES.search(said) or _OVER_ROWS.search(said):
                    raise _AnswerTooLargeError(message, said)
                raise LaneQueueInputError(message)
            answer = json.loads(done.stdout)
            if answer["status"] != "ok" or (answer["truncated"] and not cut_ok):
                raise LaneQueueInputError(
                    f"lane-rows: status={answer['status']} truncated={answer['truncated']}"
                )
            return cast(dict[str, Any], answer)
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError) as exc:
            raise LaneQueueInputError(f"lane-rows: {type(exc).__name__}") from exc

    @staticmethod
    def cells(raw: str) -> dict[str, str]:
        cells: dict[str, str] = {}
        for cell in raw.split(" | "):
            key, sep, value = cell.partition("=")
            if sep and key.strip() and key.strip() not in cells:
                cells[key.strip()] = value.strip()
        return cells

    @staticmethod
    def when(row: Mapping[str, Any]) -> datetime | None:
        stamp = str(
            row.get("row_timestamp") or str(row.get("raw_row", "")).split(" | ", 1)[0]
        ).strip()
        try:
            return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        except ValueError:
            return None

    @staticmethod
    def failed_start(cells: Mapping[str, str]) -> bool:
        code = cells.get("exit", "")
        if not cells.get("status") or not code.isdigit():
            return False
        # 75: a host refused the start. A runner's own refusal is any other code but 0.
        if code == "75":
            return True
        return cells.get("host") == "none" and code != "0"

    @staticmethod
    def proof(at: datetime, raw: str, cells: Mapping[str, str]) -> ModelFailedProof:
        """The failed start a STATUS row proves, with what the runner printed, one statement a line."""
        code = int(cells["exit"])
        said = [
            *raw.rsplit(" | ", 1)[-1].split("; "),
            f"status={cells['status']} exit={code}",
        ]
        return ModelFailedProof(
            at=at, code=code, said=cells["status"] if code == 75 else "\n".join(said)
        )

    @staticmethod
    def start_evidence(
        sent_at: datetime, rows: Sequence[Mapping[str, Any]]
    ) -> ModelStartEvidence:
        """The evidence alone of one lane's rows; an ambiguous reading shows none."""
        reading = send_reading(sent_at, rows, end_kind=lambda _row: "")
        return NO_EVIDENCE if reading is None else reading.evidence

    @staticmethod
    def send_reading(
        sent_at: datetime, rows: Sequence[Mapping[str, Any]], *, end_kind: EndKind
    ) -> ModelSendReading | None:
        """The newest claim, end and failed start of one lane's rows that can belong to the send of ``sent_at``.

        A row whose time cannot be read makes the whole reading ambiguous: None, so nothing is concluded from the rest.
        """
        read: list[tuple[str, datetime, dict[str, str], str]] = []
        for row in {str(row["raw_row"]): row for row in rows}.values():
            when = _when(row)
            if when is None:
                return None
            raw = str(row["raw_row"])
            read.append((str(row["row_type"]), when, _cells(raw), raw))
        claims = [
            (when, cells.get("run", ""))
            for kind, when, cells, _ in read
            if kind == "CLAIM"
        ]
        ends: list[tuple[datetime, str]] = []
        for kind, when, cells, raw in read:
            if kind != "TERMINAL":
                continue
            run = cells.get("run", "")
            if run:
                if any(named == run and sent_at < at <= when for at, named in claims):
                    ends.append((when, end_kind({"raw_row": raw})))
            elif sum(1 for at, _ in claims if sent_at < at <= when) <= 1:
                ends.append((when, end_kind({"raw_row": raw})))
        failed = [
            _proof(when, raw, cells)
            for kind, when, cells, raw in read
            if kind == "STATUS" and _failed_start(cells)
        ]
        end_at = max((at for at, _ in ends), default=None)
        failed_at = max((each.at for each in failed), default=None)
        return ModelSendReading(
            evidence=ModelStartEvidence(
                claim_at=max((at for at, _ in claims), default=None),
                end_at=end_at,
                failed_at=failed_at,
            ),
            proofs=tuple(
                sorted(
                    (each for each in failed if each.at == failed_at),
                    key=lambda each: (each.code, each.said),
                )
            ),
            end_kinds=tuple(sorted({kind for at, kind in ends if at == end_at})),
        )

    @staticmethod
    def spans(since: datetime, until: datetime) -> Iterator[tuple[datetime, datetime]]:
        """``since`` to ``until`` cut at each UTC midnight, both bounds inclusive: no read covers more than one day."""
        start = since
        while start <= until:
            end = min(until, start.replace(hour=23, minute=59, second=59))
            yield start, end
            start = datetime.fromordinal(end.toordinal() + 1).replace(tzinfo=end.tzinfo)

    @staticmethod
    def ends_at(answer: Mapping[str, Any], until: datetime) -> bool:
        try:
            return datetime.fromisoformat(str(answer["window_until"])) == until
        except (KeyError, ValueError):
            return False

    @staticmethod
    def send_rows(
        config: Mapping[str, Any],
        argv: Sequence[str],
        lanes: Sequence[str],
        since: datetime,
        until: datetime,
    ) -> list[dict[str, Any]]:
        """Every page of the lanes' CLAIM, TERMINAL and STATUS rows from ``since`` to ``until``, or a refusal.

        A page over the byte bound is asked again smaller, and a span the node refuses for its row count is read as two
        halves. Nothing is left out: a page that is cut or refused, or whose window ends elsewhere, raises, and so does a
        chain whose total moves or whose rows do not add up to it. So does a cursor given twice and a row on two pages:
        either can stand in for a row that was never read. An equal total does not prove one state of the source.
        """
        query: dict[str, Any] = {
            "query": "rows",
            "kinds": ["CLAIM", "TERMINAL", "STATUS"],
            "lanes": list(lanes),
            "since": _stamp(since),
            "until": _stamp(until),
            "full": True,
        }
        page_size = int(config["row_limit"])
        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        total: object = None
        cursors: set[str] = set()
        paged_rows: set[str] = set()
        while True:
            paged = {**query, "page_size": page_size}
            if cursor:
                paged["cursor"] = cursor
            try:
                answer = _ask(config, argv, paged)
            except _AnswerTooLargeError as exc:
                if exc.over_rows:
                    first, last = int(since.timestamp()), int(until.timestamp())
                    if first >= last:
                        raise
                    middle = (first + last) // 2
                    return [
                        row
                        for low, high in ((first, middle), (middle + 1, last))
                        for row in _send_rows(
                            config,
                            argv,
                            lanes,
                            datetime.fromtimestamp(low, UTC),
                            datetime.fromtimestamp(high, UTC),
                        )
                    ]
                if page_size <= 1:
                    raise
                page_size = max(1, min(exc.offered or page_size // 2, page_size - 1))
                continue
            if not _ends_at(answer, until):
                raise LaneQueueInputError(
                    "lane-rows: the answer's window does not end at the asked mark"
                )
            if total is None:
                total = answer.get("matched")
            if answer.get("matched") != total:
                raise LaneQueueInputError("lane-rows: the total moved between pages")
            page = {str(row["raw_row"]) for row in answer["rows"]}
            if page & paged_rows:
                raise LaneQueueInputError("lane-rows: a row came on two pages")
            paged_rows |= page
            rows.extend(answer["rows"])
            cursor = answer.get("next_cursor")
            if not cursor:
                if len(rows) != total:
                    raise LaneQueueInputError(
                        f"lane-rows: {len(rows)} rows read of a total of {total}"
                    )
                return rows
            if cursor in cursors:
                raise LaneQueueInputError("lane-rows: a cursor came again")
            cursors.add(cursor)

    @staticmethod
    def send_reader(
        config: Mapping[str, Any],
        environ: Mapping[str, str],
        now: Callable[[], datetime] | None = None,
    ) -> SendReader:
        """Reads each sent lane's CLAIM, TERMINAL and STATUS rows by name, one query at a time.

        A part of the lanes is read from its earliest send, with no lookback, up to one upper mark taken when the reading
        starts, a day at a time and every page of it. A part that cannot be read whole is left out of the answer, so its
        lines are judged on no evidence.
        """
        from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
            _end_identity,
        )

        def read(sent: Mapping[str, datetime]) -> dict[str, ModelSendReading]:
            command = shlex.split(environ.get(str(config["command_env"]), ""))
            found: dict[str, ModelSendReading] = {}
            if not command:
                sys.stderr.write(f"lane-rows: {config['command_env']} is not set\n")
                return found
            argv = [*command, *map(str, config["command_args"])]
            mark = (now() if now else datetime.now(UTC)).astimezone(UTC)
            mark = mark.replace(microsecond=0)
            # Lanes sent at about the same time share a part, so an old send does not widen the read of every new one.
            lanes = sorted(sent, key=lambda lane: (sent[lane], lane))
            parts = [
                lanes[at : at + _LANES_A_READ]
                for at in range(0, len(lanes), _LANES_A_READ)
            ]
            while parts:
                part = parts.pop(0)
                since = min(sent[lane] for lane in part).astimezone(UTC)
                try:
                    rows = [
                        row
                        for low, high in _spans(
                            min(since.replace(microsecond=0), mark), mark
                        )
                        for row in _send_rows(config, argv, part, low, high)
                    ]
                except _AnswerTooLargeError as exc:
                    if len(part) > 1 and not exc.over_rows:
                        half = len(part) // 2
                        parts[:0] = [part[:half], part[half:]]
                    else:
                        sys.stderr.write(f"lane-rows: {part[0]} not read: {exc}\n")
                    continue
                except LaneQueueInputError as exc:
                    sys.stderr.write(
                        f"lane-rows: {len(part)} sent lanes not read: {exc}\n"
                    )
                    continue
                for lane in part:
                    own = [row for row in rows if str(row.get("row_lane")) == lane]
                    reading = send_reading(sent[lane], own, end_kind=_end_identity)
                    if reading is None:
                        sys.stderr.write(f"lane-rows: {lane} has a row with no time\n")
                        continue
                    found[lane] = reading
            return found

        return read


_stamp = HandlerRecordReading.stamp
_ask = HandlerRecordReading.ask
_cells = HandlerRecordReading.cells
_when = HandlerRecordReading.when
_failed_start = HandlerRecordReading.failed_start
_proof = HandlerRecordReading.proof
start_evidence = HandlerRecordReading.start_evidence
send_reading = HandlerRecordReading.send_reading
_spans = HandlerRecordReading.spans
_ends_at = HandlerRecordReading.ends_at
_send_rows = HandlerRecordReading.send_rows
send_reader = HandlerRecordReading.send_reader
