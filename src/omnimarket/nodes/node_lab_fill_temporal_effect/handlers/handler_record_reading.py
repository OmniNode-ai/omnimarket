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
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_reading import (
    ModelFailedProof,
    ModelLastLook,
    ModelSendReading,
    ModelSentRows,
    ModelSentRowsReading,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    ModelStartEvidence,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
        FloorFillQueue,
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
#: The queue store's name of the latest reading step; no lane name starts with ``@``.
READING_STEP_KEY = "@reading-step"
#: The queue store's name of what the second reading of kept days carries from one step to the next: whether it is
#: owed, and when the read of a day last failed.
KEPT_DAY_KEY = "@kept-day-reading"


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
        remaining: Callable[[], float] | None = None,
    ) -> dict[str, Any]:
        """One query's answer; an answer that is not whole refuses, unless the caller takes one cut to its limit.

        With ``remaining``, the seconds left to the caller's deadline, a request is not begun once none are left and one
        under way is ended by it."""
        limit: float = int(config["timeout_seconds"])
        if remaining is not None:
            left = remaining()
            if left <= 0:
                raise LaneQueueInputError("lane-rows: the deadline passed, not asked")
            limit = min(limit, left)
        try:
            done = subprocess.run(
                argv,
                input=json.dumps(query),
                capture_output=True,
                text=True,
                timeout=limit,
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
    def send_ticket(queue: FloorFillQueue, lane: str, row: Mapping[str, Any]) -> str:
        """The ticket of the lane's send: the one kept with it, else the one its line names."""
        if stored := row.get("send_ticket"):
            return str(stored)
        cells = (queue.document(lane) or "").split("\t")
        return cells[1] if len(cells) > 1 else ""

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
        sent_at: datetime,
        rows: Sequence[Mapping[str, Any]],
        *,
        end_kind: EndKind,
        ticket: str = "",
    ) -> ModelSendReading | None:
        """The newest claim, end and failed start of one lane's rows that can belong to the send of ``sent_at``.

        A failed start a row reports for another ticket than ``ticket``, the send's, is none of this send.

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
        failed: list[ModelFailedProof] = []
        other_ticket: set[datetime] = set()
        for kind, when, cells, raw in read:
            if kind != "STATUS" or not _failed_start(cells):
                continue
            if ticket and cells.get("ticket", ticket) != ticket:
                other_ticket.add(when)
            else:
                failed.append(_proof(when, raw, cells))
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
            other_ticket_at=tuple(sorted(other_ticket)),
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
        remaining: Callable[[], float] | None = None,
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
                answer = _ask(config, argv, paged, remaining=remaining)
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
                            remaining,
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
            if len(page) != len(answer["rows"]):
                raise LaneQueueInputError("lane-rows: a row came twice on one page")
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
    def read_sends(
        queue: FloorFillQueue,
        sent: Mapping[str, datetime],
        config: Mapping[str, Any],
        environ: Mapping[str, str],
        now: Callable[[], datetime] | None = None,
        deadline: datetime | None = None,
        proofs: Mapping[str, str] | None = None,
    ) -> None:
        """The reading step: each sent lane's CLAIM, TERMINAL and STATUS rows read by name and kept in the queue.

        Parts of the lanes are read in turn, the longest waiting first, and the turn is stored, so a stopped step
        starves nobody. A part is read from its earliest send up to one upper mark taken when the step starts, a day at
        a time and every page of it. A day that ended ``seal_seconds`` before that mark, the age at which the lane-rows
        read takes a slot as final, is kept as read whole and not read again. A part whose every day was read is
        marked as reaching the upper mark; one that could not be read whole keeps the days it did read. Every request is
        bound by ``deadline``.

        A day kept as read whole is not final: after all parts, with the time that is left, each step reads again one
        kept day (``read_kept_day``), which never decides whether a lane's reading is complete. A step that had no time
        for it owes it, and the next step with no unread day reads it before the parts. ``proofs`` names the lanes whose line may be started a second time, each by the proof it rests on:
        for such a lane every day from its send is read again, in a record of its own that goes on where it stopped.
        """
        proofs = proofs or {}
        command = shlex.split(environ.get(str(config["command_env"]), ""))
        if not command:
            sys.stderr.write(f"lane-rows: {config['command_env']} is not set\n")
            return
        argv = [*command, *map(str, config["command_args"])]

        def clock() -> datetime:
            return (now() if now else datetime.now(UTC)).astimezone(UTC)

        def remaining() -> float:
            return (deadline - clock()).total_seconds() if deadline else float("inf")

        mark = clock().replace(microsecond=0)
        seal = timedelta(seconds=int(config["seal_seconds"]))
        # Every earlier completion stops counting here: a stored reading answers only when the latest step read its
        # send whole and saved every day and row of it. Nothing is read when even this cannot be written.
        step = str(uuid4())
        queue.put_document(READING_STEP_KEY, step)
        stored = queue.readings(sent)
        rows_now = queue.rows()
        numbers = {lane: int(rows_now.get(lane, {}).get("send_no", 0)) for lane in sent}
        held = {
            lane: each
            for lane, at in sent.items()
            if (each := stored.get(lane, {})).get("sent") == at.isoformat()
            and each.get("send_no", 0) == numbers[lane]
        }
        # Never read first, then the one read longest ago.
        lanes = sorted(
            sent,
            key=lambda lane: (held.get(lane, {}).get("turn", ""), sent[lane], lane),
        )

        def keep(lane: str, **more: Any) -> bool:
            return queue.keep_reading(
                lane, sent[lane].isoformat(), send_no=numbers[lane], **more
            )

        def took_turn(part: Sequence[str]) -> list[str]:
            """The lanes of ``part`` whose turn was stored; a lane the store refuses is named."""
            took = [lane for lane in part if keep(lane, turn=_stamp(clock()))]
            if len(took) < len(part):
                sys.stderr.write(
                    f"lane-rows: the turn of {len(part) - len(took)} sent lanes was not stored\n"
                )
            return took

        # The first part has the whole step, so it takes its turn as it begins. A lane whose turn cannot be stored
        # cannot keep a reading either: it is left out, and the next lanes fill its place.
        head: list[str] = []
        refused = 0
        while lanes and len(head) < _LANES_A_READ and remaining() > 0:
            lane = lanes.pop(0)
            if keep(lane, turn=_stamp(clock())):
                head.append(lane)
            else:
                refused += 1
        if refused:
            sys.stderr.write(
                f"lane-rows: the turn of {refused} sent lanes was not stored\n"
            )
        parts = [head] if head else []
        parts += [
            lanes[at : at + _LANES_A_READ] for at in range(0, len(lanes), _LANES_A_READ)
        ]

        def read_again(lane: str) -> Sequence[str]:
            """The days the full reading of this lane's proof already covers."""
            full = held.get(lane, {}).get("full", {})
            return full.get("days", ()) if full.get("id") == proofs.get(lane) else ()

        def unread(lane: str) -> bool:
            """Whether a day of this lane that can be kept as read whole is not kept yet."""
            days = held.get(lane, {}).get("days", ())
            since = sent[lane].astimezone(UTC).replace(microsecond=0)
            return any(
                mark - high >= seal and low.date().isoformat() not in days
                for low, high in _spans(min(since, mark), mark)
            )

        def kept_day() -> bool:
            return _read_kept_day(
                queue,
                {lane: each.get("days", ()) for lane, each in held.items()},
                sent,
                numbers,
                config,
                argv,
                clock=clock,
                remaining=remaining,
                proofs=proofs,
            )

        second = json.loads(queue.document(KEPT_DAY_KEY) or "{}")
        tried_first = bool(second.get("owed")) and not any(map(unread, sent))
        if tried_first:
            tried_first = kept_day()
        first = True
        while parts and remaining() > 0:
            part = parts.pop(0)
            # A later part takes its turn only once it was read or failed on its own: cut by the deadline, it keeps
            # its place.
            whole = False
            #: The lanes of which a day or a row of this step was not saved: no mark of theirs moves.
            unsaved: set[str] = set()
            since = min(sent[lane] for lane in part).astimezone(UTC)
            try:
                for low, high in _spans(min(since.replace(microsecond=0), mark), mark):
                    day = low.date().isoformat()
                    need = [
                        lane
                        for lane in part
                        if sent[lane] <= high
                        and (
                            day not in held.get(lane, {}).get("days", ())
                            or (lane in proofs and day not in read_again(lane))
                        )
                    ]
                    if not need:
                        continue
                    rows = _send_rows(config, argv, need, low, high, remaining)
                    ended = high.replace(hour=23, minute=59, second=59) == high
                    final = day if ended and mark - high >= seal else None
                    for lane in need:
                        if not keep(
                            lane,
                            rows=[r for r in rows if str(r.get("row_lane")) == lane],
                            day=final,
                            checked={day: _stamp(clock())},
                            full=proofs.get(lane, ""),
                            full_day=final,
                        ):
                            unsaved.add(lane)
            except _AnswerTooLargeError as exc:
                if len(part) > 1 and not exc.over_rows:
                    half = len(part) // 2
                    parts[:0] = [part[:half], part[half:]]
                    continue
                sys.stderr.write(f"lane-rows: {part[0]} not read: {exc}\n")
            except LaneQueueInputError as exc:
                sys.stderr.write(f"lane-rows: {len(part)} sent lanes not read: {exc}\n")
            else:
                whole = True
                for lane in part:
                    if lane not in unsaved:
                        keep(
                            lane,
                            upto=_stamp(mark),
                            done=step,
                            full=proofs.get(lane, ""),
                            full_upto=_stamp(mark) if lane in proofs else "",
                        )
                if unsaved:
                    sys.stderr.write(
                        f"lane-rows: rows of {len(unsaved)} sent lanes were read and not saved\n"
                    )
            if not first and (whole or remaining() > 0):
                took_turn(part)
            first = False
        if not tried_first:
            kept_day()

    @staticmethod
    def read_kept_day(
        queue: FloorFillQueue,
        kept: Mapping[str, Sequence[str]],
        sent: Mapping[str, datetime],
        numbers: Mapping[str, int],
        config: Mapping[str, Any],
        argv: Sequence[str],
        *,
        clock: Callable[[], datetime],
        remaining: Callable[[], float],
        proofs: Mapping[str, str],
    ) -> bool:
        """Read again the one kept day whose last check is the oldest over all sent lanes, for every lane keeping it.

        ``kept`` names each lane's days kept before this step, so a day is not read twice in one step.

        A lane's check of the day moves only when its rows were read and saved. A day whose read failed waits until the
        others had their turn, so it holds none of them back. False when the step had no time for it: it is owed then."""
        stored = queue.readings(sent)
        keeping: dict[str, list[str]] = {}
        checked: dict[tuple[str, str], str] = {}
        for lane, days in kept.items():
            for day in days:
                keeping.setdefault(day, []).append(lane)
                checked[day, lane] = (
                    stored.get(lane, {}).get("checked", {}).get(day, "")
                )
        state = json.loads(queue.document(KEPT_DAY_KEY) or "{}")
        tried = {
            day: at for day, at in state.get("tried", {}).items() if day in keeping
        }

        def due(day: str) -> tuple[str, str]:
            oldest = min(checked[day, lane] for lane in keeping[day])
            return max(oldest, tried.get(day, "")), day

        owed = False
        if keeping:
            day = min(keeping, key=due)
            lanes = sorted(keeping[day], key=lambda lane: (checked[day, lane], lane))
            parts = [
                lanes[at : at + _LANES_A_READ]
                for at in range(0, len(lanes), _LANES_A_READ)
            ]
            while parts:
                if remaining() <= 0:
                    owed = True
                    break
                part = parts.pop(0)
                start = datetime.fromisoformat(day).replace(tzinfo=UTC)
                since = min(sent[lane] for lane in part).astimezone(UTC)
                low = max(start, since.replace(microsecond=0))
                high = start.replace(hour=23, minute=59, second=59)
                try:
                    rows = _send_rows(config, argv, part, low, high, remaining)
                except _AnswerTooLargeError as exc:
                    if len(part) > 1 and not exc.over_rows:
                        half = len(part) // 2
                        parts[:0] = [part[:half], part[half:]]
                        continue
                    sys.stderr.write(f"lane-rows: {day} not read again: {exc}\n")
                    tried[day] = _stamp(clock())
                    break
                except LaneQueueInputError as exc:
                    sys.stderr.write(f"lane-rows: {day} not read again: {exc}\n")
                    if remaining() <= 0:
                        owed = True
                    else:
                        tried[day] = _stamp(clock())
                    break
                unsaved = [
                    lane
                    for lane in part
                    if not queue.keep_reading(
                        lane,
                        sent[lane].isoformat(),
                        send_no=numbers[lane],
                        rows=[r for r in rows if str(r.get("row_lane")) == lane],
                        checked={day: _stamp(clock())},
                        full=proofs.get(lane, ""),
                        full_day=day,
                    )
                ]
                if unsaved:
                    sys.stderr.write(
                        f"lane-rows: rows of {len(unsaved)} sent lanes were read again and not saved\n"
                    )
                    tried[day] = _stamp(clock())
        fresh = {"owed": owed, "tried": tried}
        if fresh != state:
            try:
                queue.put_document(KEPT_DAY_KEY, json.dumps(fresh))
            except RuntimeError as exc:
                sys.stderr.write(
                    f"lane-rows: the kept-day turn was not stored: {exc}\n"
                )
        return not owed

    @staticmethod
    def stored_reader(queue: FloorFillQueue) -> SendReader:
        """Reads nothing by name: each sent line's reading is today's reader over every row the queue holds of it.

        A line with no reading that reached an upper mark is left out, so it is judged on no evidence."""
        from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
            _end_identity,
        )

        def read(sent: Mapping[str, datetime]) -> dict[str, ModelSendReading]:
            found: dict[str, ModelSendReading] = {}
            stored = queue.readings(sent)
            rows_now = queue.rows()
            step = queue.document(READING_STEP_KEY)
            for lane, at in sent.items():
                kept = stored.get(lane, {})
                if kept.get("sent") != at.isoformat() or not kept.get("upto"):
                    continue
                if not step or kept.get("done") != step:
                    continue
                if kept.get("send_no", 0) != int(
                    rows_now.get(lane, {}).get("send_no", 0)
                ):
                    continue
                reading = send_reading(
                    at,
                    list(kept["rows"].values()),
                    end_kind=_end_identity,
                    ticket=_send_ticket(queue, lane, rows_now.get(lane, {})),
                )
                if reading is None:
                    sys.stderr.write(f"lane-rows: {lane} has a row with no time\n")
                    continue
                upto = datetime.fromisoformat(kept["upto"].replace("Z", "+00:00"))
                full = kept.get("full", {})
                found[lane] = reading.model_copy(
                    update={
                        "upto": upto,
                        "full_id": full.get("id", "") if full.get("upto") else "",
                    }
                )
            return found

        return read

    @staticmethod
    def read_line(
        queue: FloorFillQueue,
        lane: str,
        sent_at: datetime,
        deadline: datetime,
        *,
        config: Mapping[str, Any],
        environ: Mapping[str, str],
        now: Callable[[], datetime],
    ) -> ModelLastLook | None:
        """The last look at one line: its rows from the last moment covered up to now, that second included, joined
        with the stored ones and read by today's reader. None when it could not be read whole by ``deadline``; what was
        read is kept either way."""
        from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
            _end_identity,
        )

        command = shlex.split(environ.get(str(config["command_env"]), ""))
        if not command:
            sys.stderr.write(f"lane-rows: {config['command_env']} is not set\n")
            return None
        argv = [*command, *map(str, config["command_args"])]

        def remaining() -> float:
            return (deadline - now().astimezone(UTC)).total_seconds()

        sent = sent_at.isoformat()
        row = queue.row(lane) or {}
        send_no = int(row.get("send_no", 0))
        kept = queue.readings([lane]).get(lane, {})
        same = (kept.get("sent"), kept.get("send_no", 0)) == (sent, send_no)
        covered = kept.get("upto") if same else ""
        since = (
            datetime.fromisoformat(covered.replace("Z", "+00:00"))
            if covered
            else sent_at.astimezone(UTC).replace(microsecond=0)
        )
        mark = now().astimezone(UTC).replace(microsecond=0)
        try:
            for low, high in _spans(min(since, mark), mark):
                rows = _send_rows(config, argv, [lane], low, high, remaining)
                if not queue.keep_reading(
                    lane,
                    sent,
                    send_no=send_no,
                    rows=[r for r in rows if str(r.get("row_lane")) == lane],
                ):
                    return None
        except LaneQueueInputError as exc:
            sys.stderr.write(f"lane-rows: last look at {lane} not read: {exc}\n")
            return None
        if not queue.keep_reading(lane, sent, send_no=send_no, upto=_stamp(mark)):
            return None
        stored = list(queue.readings([lane])[lane]["rows"].values())
        return last_reading(
            sent_at,
            stored,
            end_kind=_end_identity,
            ticket=_send_ticket(queue, lane, row),
        )

    @staticmethod
    def last_reading(
        sent_at: datetime,
        rows: Sequence[Mapping[str, Any]],
        *,
        end_kind: EndKind,
        ticket: str = "",
    ) -> ModelLastLook | None:
        """What the rows of one lane say for a last look: today's reading, and the newest end of the lane of any run."""
        reading = send_reading(sent_at, rows, end_kind=end_kind, ticket=ticket)
        if reading is None:
            return None
        ends = [
            (when, end_kind(row))
            for row in rows
            if str(row["row_type"]) == "TERMINAL"
            and (when := _when(row)) is not None
            and when > sent_at
        ]
        newest = max((when for when, _ in ends), default=None)
        return ModelLastLook(
            reading=reading,
            lane_end_at=newest,
            lane_end_kinds=tuple(
                sorted({kind for when, kind in ends if when == newest})
            ),
        )


_stamp = HandlerRecordReading.stamp
_ask = HandlerRecordReading.ask
_cells = HandlerRecordReading.cells
_when = HandlerRecordReading.when
_failed_start = HandlerRecordReading.failed_start
_send_ticket = HandlerRecordReading.send_ticket
_proof = HandlerRecordReading.proof
start_evidence = HandlerRecordReading.start_evidence
send_reading = HandlerRecordReading.send_reading
_spans = HandlerRecordReading.spans
_ends_at = HandlerRecordReading.ends_at
_send_rows = HandlerRecordReading.send_rows
read_sends = HandlerRecordReading.read_sends
_read_kept_day = HandlerRecordReading.read_kept_day
stored_reader = HandlerRecordReading.stored_reader
read_line = HandlerRecordReading.read_line
last_reading = HandlerRecordReading.last_reading
