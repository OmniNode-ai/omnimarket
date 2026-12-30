# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The plan step over the queue and its sent lines (OMN-28592).

What became of each sent line, what is done with it, the status row a closed or held send owes, and which lines this
run leases. The queue is handed in; its states and its test for an unresolved line are read from it.
"""

from __future__ import annotations

import contextlib
import json
import sys
from collections.abc import (
    Callable,
    Collection,
    Mapping,
    Sequence,
)
from datetime import (
    UTC,
    datetime,
    timedelta,
)
from typing import (
    TYPE_CHECKING,
    Any,
)
from uuid import NAMESPACE_URL, uuid5

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    MERGED,
    MERGED_REASON_PREFIX,
    DraftPrReader,
    GonePrReader,
    named_prs,
    second_lane_prs,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ALREADY_MET_REASON_PREFIX,
    NO_TICKET,
    LaneQueueError,
    ModelHolding,
    ModelLaneQueueBounds,
    ModelLaneQueuePlan,
    ModelLaneQueueUnplaced,
    RefusedHook,
    SendReader,
    _age,
    _carry_end,
    _cells_named,
    _is_analysis_line,
    _line_of,
    _lines_in_flight,
    _repairs_draft,
    _settle_unplaced,
    _told,
    end_line,
    ended_status_row,
    refusal_status_row,
    retire_gone_pr,
    start_until,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    EXIT_NO_HOST,
    judge,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.lab_fill_bounds import (
    schedule_execution_timeout,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlacesRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_reading import (
    ModelFailedProof,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_resolution import (
    _Judged,
    _JudgedCrash,
    _SentVerdict,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    EnumSentLineVerdict,
    ModelSentLine,
    ModelSentLineAnswer,
    ModelSentLineRequest,
    ModelStartEvidence,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_places import (
    ProtocolQueuePlaces,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
        FloorFillQueue,
        LineReader,
    )

HELD_REASON = "no claim, end or failed start read after the send"
CUT_REASON = "the reading of the record was not complete"
CONFLICT_REASON = "rows of one instant say different things about the send"
#: The queue store's row of the lanes the last plan read as crashed; no lane name starts with ``@``.
CRASHED_KEY = "@read-crashed"
#: The kinds of owed notice that tell of a closed send; every other kind is a change of a hold.
NOTICE_REFUSED = "refused"
NOTICE_ENDED = "ended"


def judge_sent_line(
    send: ModelSentLine, evidence: ModelStartEvidence
) -> EnumSentLineVerdict:
    candidates = []
    if evidence.end_at is not None and evidence.end_at > send.started_at:
        candidates.append((evidence.end_at, 3))
    if evidence.claim_at is not None and evidence.claim_at > send.started_at:
        candidates.append((evidence.claim_at, 2))
    if evidence.failed_at is not None and evidence.failed_at > send.started_at:
        candidates.append((evidence.failed_at, 1))
    if not candidates:
        return (
            EnumSentLineVerdict.HOLD if send.clock_passed else EnumSentLineVerdict.WAIT
        )
    newest = max((t for t, _ in candidates))
    best_priority = max((p for t, p in candidates if t == newest))
    return (
        EnumSentLineVerdict.STARTED
        if best_priority >= 2
        else EnumSentLineVerdict.FAILED
    )


def second_start_stands(
    ground: str,
    sent_at: datetime,
    proof_at: datetime,
    proof_code: int,
    proof_identity: str,
    claim_at: datetime | None,
    end_at: datetime | None,
    end_kinds: tuple[str, ...],
    failed_at: datetime | None,
    failed_codes: tuple[int, ...],
    lane_end_at: datetime | None,
    lane_end_kind: str,
) -> bool:
    claim_present = claim_at is not None and claim_at > sent_at
    end_present = end_at is not None and end_at > sent_at
    failed_present = failed_at is not None and failed_at > sent_at
    lane_present = lane_end_at is not None and lane_end_at > sent_at
    if ground == "end":
        return (
            end_present
            and end_at == proof_at
            and end_kinds == (proof_identity,)
            and lane_present
            and lane_end_at == proof_at
            and lane_end_kind == proof_identity
            and (claim_at is None or not claim_present or claim_at < proof_at)
            and (failed_at is None or not failed_present or failed_at <= proof_at)
        )
    if ground == "failed":
        return (
            (failed_at is None or not failed_present or failed_at <= proof_at)
            and (
                not failed_present
                or failed_at != proof_at
                or failed_codes == (proof_code,)
            )
            and (claim_at is None or not claim_present or claim_at < proof_at)
            and (end_at is None or not end_present or end_at < proof_at)
        )
    if ground == "refused":
        return (
            not claim_present
            and not end_present
            and (not failed_present or failed_codes == (proof_code,))
        )
    return False


def proof_id(second: Mapping[str, Any]) -> str:
    """Names the send and the proof a second start rests on; another proof or another send is another name."""
    return "/".join(
        str(second.get(key, ""))
        for key in ("send_no", "ground", "at", "code", "identity")
    )


class HandlerSentLines:
    """Judges one sent line, and runs the plan step that applies those judgements to a queue."""

    def handle(self, request: ModelSentLineRequest) -> ModelSentLineAnswer:
        return ModelSentLineAnswer(
            verdict=judge_sent_line(request.send, request.evidence)
        )

    @staticmethod
    def send_keys(
        row: Mapping[str, Any], ticket_now: str, prs_now: tuple[str, ...]
    ) -> tuple[str, tuple[str, ...]]:
        stored_ticket = row.get("send_ticket")
        ticket = (
            stored_ticket
            if isinstance(stored_ticket, str) and stored_ticket
            else ticket_now
        )
        prs = tuple(row["send_prs"]) if "send_prs" in row else prs_now
        return ticket, prs

    @staticmethod
    def append_requests(
        rows: Sequence[str], limit: int
    ) -> list[tuple[str, tuple[str, ...]]]:
        # Collect groups in order of first row. Transition rows are singletons;
        # other rows accumulate into a current group until adding one would exceed limit.
        # Each entry: (first_index, request_id, rows_tuple)
        entries: list[tuple[int, str, tuple[str, ...]]] = []
        current: list[str] = []
        current_cost = 0
        current_first = -1

        def flush() -> None:
            nonlocal current, current_cost, current_first
            if current:
                rid = str(uuid5(NAMESPACE_URL, "onex:lane-queue:" + "\n".join(current)))
                entries.append((current_first, rid, tuple(current)))
                current = []
                current_cost = 0
                current_first = -1

        for idx, row in enumerate(rows):
            cells = row.split(" | ")
            transition_id = None
            for cell in cells:
                if cell.startswith("transition="):
                    transition_id = cell[len("transition=") :]
                    break
            if transition_id is not None:
                rid = str(
                    uuid5(NAMESPACE_URL, "onex:lane-queue:transition:" + transition_id)
                )
                entries.append((idx, rid, (row,)))
                continue
            cost = len(row) + 50
            if current and current_cost + cost > limit:
                flush()
            if not current:
                current_first = idx
            current.append(row)
            current_cost += cost
        flush()
        entries.sort(key=lambda e: e[0])
        return [(rid, tup) for _, rid, tup in entries]

    @staticmethod
    def utc_stamp(value: object) -> str:
        parsed = datetime.fromisoformat(str(value)).astimezone(UTC)
        return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def owed_status_row(lane: str, owed: Mapping[str, Any]) -> str:
        """The STATUS row an owed entry renders, from the stored values only, so every repeat is the same bytes."""
        transition = str(owed["id"])
        kind = transition.rpartition("/")[2]
        ticket = str(owed.get("ticket") or "")
        reason = str(owed["reason"])
        at = datetime.fromisoformat(str(owed["at"]))
        if kind == NOTICE_REFUSED:
            row = refusal_status_row(lane, ticket, reason, at)
        elif kind == NOTICE_ENDED:
            row = ended_status_row(lane, ticket, reason, at)
        else:
            named = "queue-held" if kind == "held" else "queue-held-ended"
            return (
                f"{_utc_stamp(owed['at'])} | STATUS | lane={lane} | state={named} | ticket={ticket or NO_TICKET}"
                f" | since={_utc_stamp(owed['sent'])} | outcome={kind} | transition={transition}"
                f" | reason={reason}"
            )
        return f"{row} | transition={transition}"

    @staticmethod
    def sends_to_read(
        queue: FloorFillQueue,
        rows: Mapping[str, Mapping[str, Any]],
        crashed: Collection[str],
    ) -> dict[str, datetime]:
        """When each sent line was sent, for every line whose record says something the pass still needs: numbered, with
        no recorded outcome or crashed after it was placed, and held by no live placer."""
        return {
            lane: datetime.fromisoformat(str(row["started_at"]))
            for lane, row in rows.items()
            if row.get("started_at")
            and "send_no" in row
            and (
                queue.unresolved(row)
                or (
                    (lane in crashed or row.get("crash"))
                    and row.get("state") == queue.state_done
                )
            )
            and queue.live_holder(row) is None
            # A line closed without a placement was never sent by that closing.
            and not str(row.get("reason", "")).startswith(
                (MERGED_REASON_PREFIX, ALREADY_MET_REASON_PREFIX)
            )
        }

    @staticmethod
    def read_step(
        queue: FloorFillQueue,
        *,
        read_sends: Callable[..., None],
        config: Mapping[str, Any],
        environ: Mapping[str, str],
        now: Callable[[], datetime],
        deadline: datetime,
    ) -> None:
        """The reading step, run after the place step of a pass: what it reads counts from the next pass on.

        It never fails the pass that runs it, whose lines are already placed; what it did not read is read later."""
        try:
            crashed = json.loads(queue.document(CRASHED_KEY) or "[]")
            rows = queue.rows()
            sent = _sends_to_read(queue, rows, crashed)
            if sent:
                proofs = {
                    lane: proof_id(second)
                    for lane in sent
                    if (second := rows[lane].get("second"))
                    and second.get("send_no") == int(rows[lane].get("send_no", 0))
                }
                read_sends(queue, sent, config, environ, now, deadline, proofs=proofs)
        except Exception as exc:
            sys.stderr.write(f"lane-rows: reading step failed: {type(exc).__name__}\n")

    @staticmethod
    def read_after_place(
        queue: FloorFillQueue,
        *,
        read_sends: Callable[..., None],
        config: Mapping[str, Any],
        environ: Mapping[str, str],
        now: Callable[[], datetime],
        placer: str,
        started: datetime,
    ) -> None:
        """The reading step of the queue's place verb, ended by the step's own limit.

        ``started`` is when the step began. The time to store and return is the ledger append's limit, the last write the
        step makes; no setting names a time for the reading step itself."""
        deadline = start_until(
            placer,
            now=started,
            execution_seconds=int(
                schedule_execution_timeout(
                    timedelta(seconds=int(config["interval_seconds"]))
                ).total_seconds()
            ),
            activity_seconds=int(config["activity_timeout_seconds"]),
            place_seconds=int(config["ledger_append"]["timeout_seconds"]),
        )
        _read_step(
            queue,
            read_sends=read_sends,
            config=config["lane_rows"],
            environ=environ,
            now=now,
            deadline=deadline,
        )

    @staticmethod
    def resolve_sends(
        queue: FloorFillQueue,
        rows: Mapping[str, Mapping[str, Any]],
        *,
        crashed: Mapping[str, datetime],
        now: datetime,
        settle: timedelta,
        grace: timedelta,
        host_state: Mapping[str, tuple[datetime, str]],
        runner_refused: Mapping[str, tuple[datetime, int, str]],
        send_reader: SendReader,
        on_holding: Callable[[Sequence[ModelHolding]], None] | None = None,
    ) -> _Judged:
        """The verdict of every sent line with no recorded outcome and no live holder, and the lanes whose crash is the
        newest event of their send. Every line is judged before the first hold is written, so ``on_holding`` is told of
        all of them. A verdict other than a failed start is stored here; one whose write failed is dropped, and a failed
        start is stored by the write that disposes of the line. A line sent before sends were numbered is not looked at."""
        sent = _sends_to_read(queue, rows, crashed)
        found = send_reader(sent) if sent else {}

        def verified(
            lane: str,
            send_no: int,
            reading_full: str,
            fresh: bool,
            proof: Mapping[str, Any],
        ) -> tuple[bool, bool]:
            """Keep the proof with the send; answers whether every row since the send was read again after it, and
            whether the same proof was already kept by an earlier pass. A reading taken for this answer is such a
            reading itself."""
            second = {**proof, "send_no": send_no}
            waited = rows[lane].get("second") == second
            if not queue.mark_second(lane, send_no, proof):
                return False, waited
            return fresh or reading_full == proof_id(second), waited

        verdicts: dict[str, _SentVerdict] = {}
        crashes: dict[str, _JudgedCrash] = {}
        holding: list[ModelHolding] = []
        for lane, at in sent.items():
            row = rows[lane]
            send_no = int(row.get("send_no", 0))
            unresolved = queue.unresolved(row)
            if row.get("state") == queue.state_done:
                placed = _age(dict(row), "placed_at", now)
                passed = placed is not None and placed > grace
            else:
                passed = now - at >= settle
            # Without a complete reading of the lane nothing is concluded, whatever the lookback names.
            if (reading := found.get(lane)) is None:
                if unresolved and passed:
                    holding.append(ModelHolding(lane, send_no, CUT_REASON, at))
                continue
            evidence = reading.evidence
            proofs = list(reading.proofs)
            # The proof kept with the send stays one when the bounded reading that gave it no longer reaches it.
            kept = row.get("second") or {}
            if kept.get("send_no") == send_no and kept.get("ground") != "end":
                proofs.append(
                    ModelFailedProof(
                        at=datetime.fromisoformat(kept["at"]),
                        code=kept["code"],
                        said=kept["said"],
                    )
                )
            if (ended_on_host := host_state.get(lane)) is not None:
                stamp, status = ended_on_host
                proofs.append(ModelFailedProof(at=stamp, code=75, said=status))
            if (refused := runner_refused.get(lane)) is not None:
                stamp, code, said = refused
                proofs.append(ModelFailedProof(at=stamp, code=code, said=said))
            # What the plan read by lane name alone is no proof where this send's reading names another ticket.
            proofs = [
                each
                for each in proofs
                if each.at not in reading.other_ticket_at or each in reading.proofs
            ]
            newest_at = max((each.at for each in proofs), default=None)
            # A stored reading that did not reach a proof cannot say what came after it: the next one can.
            if reading.upto and newest_at and newest_at > reading.upto:
                if unresolved and passed:
                    holding.append(ModelHolding(lane, send_no, CUT_REASON, at))
                continue
            # Every distinct proof of the newest instant: one told twice, or by two sources, is one.
            differing = sorted(
                {(each.code, each.said) for each in proofs if each.at == newest_at}
            )
            proof = None
            if newest_at is not None:
                proof = ModelFailedProof(
                    at=newest_at, code=differing[0][0], said=differing[0][1]
                )
                evidence = evidence.model_copy(update={"failed_at": newest_at})
            end_at = evidence.end_at
            # An end of this send that nothing read is newer than.
            ended = (
                end_at is not None
                and end_at > at
                and (evidence.claim_at is None or evidence.claim_at <= end_at)
                and (evidence.failed_at is None or evidence.failed_at <= end_at)
            )
            if ended and len(reading.end_kinds) > 1:
                # Ends of one instant that would be handled differently: neither is taken.
                if unresolved and passed:
                    holding.append(ModelHolding(lane, send_no, CONFLICT_REASON, at))
                continue
            # A crash counts only as the newest event of this send.
            crash = crashed.get(lane)
            newest = ended and crash is not None and end_at == crash
            # An end at the instant of a claim is not newer than it: nothing is started a second time on it.
            unclaimed = (
                evidence.claim_at is None
                or end_at is None
                or evidence.claim_at <= at
                or evidence.claim_at < end_at
            )
            if unresolved:
                verdict = judge_sent_line(
                    ModelSentLine(started_at=at, clock_passed=passed), evidence
                )
                reason = HELD_REASON
                # Two different proofs of one instant name two different things to do with the line.
                if verdict is EnumSentLineVerdict.FAILED and len(differing) > 1:
                    verdict = (
                        EnumSentLineVerdict.HOLD if passed else EnumSentLineVerdict.WAIT
                    )
                    reason = CONFLICT_REASON
                if verdict is EnumSentLineVerdict.HOLD:
                    holding.append(ModelHolding(lane, send_no, reason, at))
                elif verdict is EnumSentLineVerdict.STARTED and not queue.settle_start(
                    lane, send_no, queue.start_started
                ):
                    continue
                if verdict is EnumSentLineVerdict.FAILED and proof is not None:
                    whole, waited = verified(
                        lane,
                        send_no,
                        reading.full_id,
                        reading.upto is None,
                        {
                            "ground": "failed",
                            "at": proof.at.isoformat(),
                            "code": proof.code,
                            "said": proof.said,
                        },
                    )
                    if whole:
                        verdicts[lane] = _SentVerdict(send_no, verdict, proof)
                    elif waited and passed:
                        holding.append(ModelHolding(lane, send_no, CUT_REASON, at))
                else:
                    verdicts[lane] = _SentVerdict(send_no, verdict, proof)
            if newest and unclaimed and crash is not None:
                whole, _ = verified(
                    lane,
                    send_no,
                    reading.full_id,
                    reading.upto is None,
                    {
                        "ground": "end",
                        "at": crash.isoformat(),
                        "identity": next(iter(reading.end_kinds), ""),
                    },
                )
                if whole:
                    crashes[lane] = _JudgedCrash(send_no, crash)
        if on_holding is not None and holding:
            on_holding(tuple(holding))
        for each in holding:
            if not queue.hold(each.lane, each.send_no, each.reason):
                verdicts.pop(each.lane, None)
                crashes.pop(each.lane, None)
        return _Judged(verdicts, crashes)

    @staticmethod
    def last_look(
        queue: FloorFillQueue,
        lane: str,
        placer: str,
        *,
        read_line: LineReader,
        deadline: datetime,
    ) -> bool:
        """Whether a second start of ``lane`` still stands on what the record holds now. The kept state is no
        permission: the whole right is read again here, and without it the line is held with its send open."""
        row = queue.row(lane) or {}
        kept = row["second"]
        sent_at = datetime.fromisoformat(str(row["started_at"]))
        found = read_line(queue, lane, sent_at, deadline)
        if found is not None:
            reading = found.reading
            identity = str(kept.get("identity", ""))
            if second_start_stands(
                str(kept["ground"]),
                sent_at,
                datetime.fromisoformat(kept["at"]),
                int(kept.get("code", 0)),
                identity,
                reading.evidence.claim_at,
                reading.evidence.end_at,
                reading.end_kinds,
                reading.evidence.failed_at,
                tuple(sorted({each.code for each in reading.proofs})),
                found.lane_end_at,
                found.lane_end_kinds[0] if len(found.lane_end_kinds) == 1 else "?",
            ):
                return True
        queue.unverify(lane, placer)
        return False

    @staticmethod
    def dispose_failed_start(
        queue: FloorFillQueue,
        lane: str,
        sent: _SentVerdict,
        *,
        bounds: ModelLaneQueueBounds,
        on_closed: RefusedHook,
        no_host: str,
    ) -> str:
        """What becomes of a send proven not to have started, in one write with its one charge and the notice it owes.
        Answers ``refused``, ``again`` or, when the row had moved on, nothing."""
        row = queue.row(lane) or {}
        proof = sent.proof

        def refused(ticket: str, reason: str) -> str:
            if not queue.dispose(
                lane,
                sent.send_no,
                state=queue.state_refused,
                reason=reason,
                notice=NOTICE_REFUSED,
                said=reason,
            ):
                return ""
            on_closed(lane, ticket, reason)
            return "refused"

        if proof is not None and proof.code != EXIT_NO_HOST:
            line = _line_of(queue, lane)
            verdict = judge(
                line.brief,
                line.pr,
                proof.code,
                proof.said,
                attempts=int(row.get("attempts", 0)),
                max_attempts=bounds.max_attempts,
            )
            if verdict.action == "refuse":
                return refused(line.ticket, verdict.reason)
            if verdict.action == "release":
                # The repair is written first: a pass that dies here judges the repaired line and repairs nothing twice.
                if (verdict.brief, verdict.pr) != (line.brief, line.pr):
                    repaired = {"brief": verdict.brief, "pr": verdict.pr}
                    if not queue.repair_document(
                        lane, sent.send_no, line.model_copy(update=repaired).raw
                    ):
                        return ""
                done = queue.dispose(
                    lane,
                    sent.send_no,
                    state=queue.state_released,
                    reason=verdict.reason,
                    attempts=1 if verdict.counted else 0,
                    delay_seconds=verdict.delay_seconds,
                )
                return "again" if done else ""
        if proof is not None and proof.code == EXIT_NO_HOST:
            ends = int(row.get("host_state_ends", 0)) + 1
            late = ends >= bounds.max_host_state_ends
            reason = f"host-state: {proof.said}"
            done = queue.dispose(
                lane,
                sent.send_no,
                state=queue.state_released,
                reason=f"{reason} after {ends} host-state ends" if late else reason,
                host_state_ends=1,
                delay_seconds=bounds.host_state_delay_seconds if late else 0,
            )
            return "again" if done else ""
        restarts = int(row.get("restarts", 0))
        if restarts < bounds.max_restarts:
            done = queue.dispose(
                lane,
                sent.send_no,
                state=queue.state_released,
                reason="never-started",
                restarts=1,
            )
            return "again" if done else ""
        reason = f"never-started after {restarts + 1} sends"
        if no_host:
            reason = f"{reason}: {no_host}"
        return refused(_cells_named(queue.document(lane) or "")[1], reason)

    @staticmethod
    def plan_old_sends(
        queue: FloorFillQueue,
        rows: dict[str, Any],
        *,
        placer: str,
        claimed: Collection[str],
        now: datetime,
        bounds: ModelLaneQueueBounds,
        crashed: Mapping[str, datetime],
        why: Mapping[str, str],
        notes: Mapping[str, Mapping[str, str]],
        no_host: Mapping[str, str],
        host_state: Mapping[str, tuple[datetime, str]],
        runner_refused: Mapping[str, tuple[datetime, int, str]],
        on_refused: RefusedHook | None,
        on_queue_ended: Callable[[str, str, str], None] | None,
        never_started: list[str],
        gave_up: list[str],
        changed: list[str],
    ) -> None:
        """The rule of a line sent before sends were numbered, unchanged: such a line may start twice or stay done
        without a claim. It is never read by name, never held and never told."""
        grace = timedelta(seconds=bounds.claim_grace_seconds)
        lookback = timedelta(seconds=bounds.claim_lookback_seconds)
        for lane, (at, code, said) in runner_refused.items():
            row = rows.get(lane) or {}
            age = _age(row, "placed_at", now)
            if "send_no" in row or row.get("state") != queue.state_done:
                continue
            if age is None or at <= now - age:
                continue
            if not queue.reopen(lane, "refused-on-host") or not queue.lease(
                lane, placer
            ):
                continue
            line = _line_of(queue, lane)
            verdict = judge(
                line.brief,
                line.pr,
                code,
                said,
                attempts=int(row.get("attempts", 0)),
                max_attempts=bounds.max_attempts,
            )
            _settle_unplaced(queue, placer, line, verdict, on_refused)
            rows[lane] = queue.row(lane) or {}
            if verdict.action == "refuse":
                gave_up.append(lane)
        for lane, row in list(rows.items()):
            if "send_no" in row:
                continue
            age = _age(row, "placed_at", now)
            # A crash older than the line's own last send is the lane's earlier life: the re-send gets its chance.
            placed = None if age is None else now - age
            crash_age = (
                now - crashed[lane]
                if lane in crashed and placed is not None and crashed[lane] > placed
                else None
            )
            reason = (
                why.get(lane, "crashed") if crash_age is not None else "never-started"
            )
            refused_by_host = (
                host_state.get(lane) if crash_age is None and placed else None
            )
            if refused_by_host is not None and refused_by_host[0] > (placed or now):
                reason = f"host-state: {refused_by_host[1]}"
            else:
                refused_by_host = None
            if (
                row.get("state") != queue.state_done
                or age is None
                or (
                    not crash_age < lookback
                    if crash_age is not None
                    else not (grace < age or refused_by_host is not None)
                    or age >= lookback
                )
                or lane in claimed
                or (lane in crashed and crash_age is None)
                or str(row.get("reason", "")).startswith(
                    (MERGED_REASON_PREFIX, ALREADY_MET_REASON_PREFIX)
                )
                or not queue.reopen(lane, reason, counted=refused_by_host is None)
            ):
                continue
            changed.append(lane)
            if (
                reason.startswith("ended-")
                and _is_analysis_line(queue, lane)
                and queue.lease(lane, placer)
            ):
                queue.complete(lane, placer, f"analysis-{reason}")
                if on_queue_ended is not None:
                    on_queue_ended(
                        lane,
                        _cells_named(queue.document(lane) or "")[1],
                        reason.removeprefix("ended-"),
                    )
                continue
            if (
                refused_by_host is not None
                and int(row.get("host_state_ends", 0)) + 1 >= bounds.max_host_state_ends
            ):
                ends = int(row.get("host_state_ends", 0)) + 1
                if queue.lease(lane, placer):
                    queue.release(
                        lane,
                        placer,
                        f"{reason} after {ends} host-state ends",
                        delay_seconds=bounds.host_state_delay_seconds,
                        counted=False,
                    )
                never_started.append(lane)
            elif refused_by_host is not None or (
                int(row.get("restarts", 0)) < bounds.max_restarts
            ):
                if crash_age is not None and reason != "crashed":
                    # A line stored before today's intake rules stays reopened and the lease loop refuses it.
                    with contextlib.suppress(LaneQueueError):
                        queue.put_document(
                            lane,
                            end_line(_line_of(queue, lane), notes.get(lane, {})).raw,
                        )
                never_started.append(lane)
            elif queue.lease(lane, placer):
                sends = int(row.get("restarts", 0)) + 1
                reason = f"{reason} after {sends} sends"
                if reason.startswith("never-started") and no_host.get(lane):
                    reason = f"{reason}: {no_host[lane]}"
                if queue.refuse(lane, placer, reason):
                    if on_queue_ended is not None and why.get(lane, "").startswith(
                        "ended-"
                    ):
                        on_queue_ended(
                            lane,
                            _cells_named(queue.document(lane) or "")[1],
                            why[lane].removeprefix("ended-"),
                        )
                    else:
                        _told(on_refused, queue, lane, reason)
                gave_up.append(lane)
        for lane in changed:
            rows[lane] = queue.row(lane) or {}

    @staticmethod
    def plan_tick(
        queue: FloorFillQueue,
        *,
        placer: str,
        room: int,
        claimed: Collection[str],
        now: datetime,
        bounds: ModelLaneQueueBounds,
        crashed: Mapping[str, datetime] | None = None,
        gone_pr: GonePrReader | None = None,
        on_refused: RefusedHook | None = None,
        why: Mapping[str, str] | None = None,
        notes: Mapping[str, Mapping[str, str]] | None = None,
        on_queue_ended: Callable[[str, str, str], None] | None = None,
        no_host: Mapping[str, str] | None = None,
        host_state: Mapping[str, tuple[datetime, str]] | None = None,
        runner_refused: Mapping[str, tuple[datetime, int, str]] | None = None,
        busy_tickets: Collection[str] = (),
        busy_prs: Collection[str] = (),
        cap_refused: Collection[str] = (),
        draft_pr: DraftPrReader | None = None,
        places: ProtocolQueuePlaces,
        send_reader: SendReader,
        on_transition: Callable[[str], None] | None = None,
        on_send_closed: RefusedHook | None = None,
        on_holding: Callable[[Sequence[ModelHolding]], None] | None = None,
    ) -> ModelLaneQueuePlan:
        """Lease this run's lines. ``claimed`` is every lane name that wrote a CLAIM inside the lookback.

        ``crashed`` maps a lane whose newest TERMINAL ended it unfinished (a crash, an outcome of partial, needs-pr-open or a
        lane error, or a block by a hook or gate that saved its work), later than its newest CLAIM, to that time: such a lane is not claimed, and its done line is reopened like a
        never-started one, counted by the same restarts. ``why`` names the reason per lane (``crashed`` or ``ended-<outcome>``)
        and ``notes`` the TERMINAL row's cells, which the re-sent brief carries with the order to continue. A line that ended a
        second time, or a ``kind: analysis`` line the first time, is closed and ``on_queue_ended(lane, ticket, outcome)`` told once.
        ``no_host`` maps a lane to the reason of its newest ``status=no-host`` STATUS row: a never-started line refused after the
        maximum sends carries it, not the bare phrase. ``host_state`` maps a lane to the stamp and status of its newest exit-75 STATUS
        row (``no-host`` among them) or of the host lane cap's refusal; a never-started line with one newer than its send is reopened at once and never spends a send: the hosts failed,
        not the line. From the ``bounds.max_host_state_ends``th in a row it waits ``bounds.host_state_delay_seconds`` first. ``gone_pr`` answers whether a pull request is merged or closed; a line continuing one that is never leased.
        ``runner_refused`` maps a lane to the stamp, exit code and words of its runner's refusal on the host: the line, already answered placed, gets the
        verdict a refused placement gets. ``busy_tickets`` are the tickets a running lane holds: no line of one is leased,
        nor a line of a ticket another pass holds or has sent and whose lane has not claimed yet. A second lane's line is
        held by its pull request instead: by ``busy_prs``, the pull requests the running lanes' CLAIMs name, and by a line
        continuing it that is leased or on its way. ``draft_pr`` answers
        whether a pull request is an open draft: a repair line (``q-pr-``) continuing one is not leased and stays queued
        until the change is ready again (OMN-27100). ``bounds.ordinary_places`` of this run's lines go to the oldest free
        lines not marked P0, ahead of the P0 ones; a second start takes none of them. A line held by its ticket or pull
        request carries that reason on its row, with no attempt counted.

        A line sent before sends were numbered keeps the rule it was sent under (``plan_old_sends``).

        A numbered send with no recorded outcome is read by ``send_reader`` and judged by ``judge_sent_line`` (OMN-28592): it is
        sent again only on a failed start, its ticket stays busy while the outcome is open, and a held line owes one STATUS
        row for each change, handed to ``on_transition``. A closed send owes its row the same way; with ``on_transition``
        that row is its only one and ``on_send_closed`` is told, without it ``on_refused`` or ``on_queue_ended`` is.
        """
        crashed = crashed or {}
        every_claim = set(claimed)
        why = why or {}
        notes = notes or {}
        settle = timedelta(seconds=bounds.settle_seconds)
        grace = timedelta(seconds=bounds.claim_grace_seconds)
        lookback = timedelta(seconds=bounds.claim_lookback_seconds)
        never_started: list[str] = []
        gave_up: list[str] = []
        # One reading of the queue answers every question below: the live store answers a key at a time (722 keys took 24 s).
        rows = queue.rows()
        claimed = set(claimed) - crashed.keys()
        # Kept for the reading step, which runs after the place step of this pass.
        queue.put_document(CRASHED_KEY, json.dumps(sorted(crashed)))
        changed: list[str] = []
        # A crash the bounded reading sees of a numbered send is kept with it at once, and leaves only when disposed of.
        for lane, at in crashed.items():
            row = rows.get(lane) or {}
            if "send_no" not in row or not row.get("started_at"):
                continue
            if at <= datetime.fromisoformat(str(row["started_at"])):
                continue
            if queue.keep_crash(
                lane,
                int(row["send_no"]),
                {
                    "at": at.isoformat(),
                    "why": why.get(lane, "crashed"),
                    "note": dict(notes.get(lane, {})),
                },
            ):
                rows[lane] = queue.row(lane) or {}
        kept_crashes = {
            lane: crash
            for lane, row in rows.items()
            if (crash := row.get("crash"))
            and crash.get("send_no") == int(row.get("send_no", 0))
        }
        crashed = {
            **{
                lane: datetime.fromisoformat(crash["at"])
                for lane, crash in kept_crashes.items()
            },
            **crashed,
        }
        why = {**{lane: c["why"] for lane, c in kept_crashes.items()}, **why}
        notes = {**{lane: c["note"] for lane, c in kept_crashes.items()}, **notes}
        _plan_old_sends(
            queue,
            rows,
            placer=placer,
            claimed=claimed,
            now=now,
            bounds=bounds,
            crashed=crashed,
            why=why,
            notes=notes,
            no_host=no_host or {},
            host_state=host_state or {},
            runner_refused=runner_refused or {},
            on_refused=on_refused,
            on_queue_ended=on_queue_ended,
            never_started=never_started,
            gave_up=gave_up,
            changed=changed,
        )
        verdicts, crashes = _resolve_sends(
            queue,
            rows,
            crashed=crashed,
            now=now,
            settle=settle,
            grace=grace,
            host_state=host_state or {},
            runner_refused=runner_refused or {},
            send_reader=send_reader,
            on_holding=on_holding,
        )

        def closed(hook: RefusedHook | None, prefix: str = "") -> RefusedHook:
            def told(lane: str, ticket: str, said: str) -> None:
                if on_transition is None:
                    if hook is not None:
                        hook(lane, ticket, said)
                elif on_send_closed is not None:
                    on_send_closed(lane, ticket, f"{prefix}{said}")

            return told

        for lane, sent in verdicts.items():
            if sent.verdict is not EnumSentLineVerdict.FAILED:
                continue
            row = rows[lane]
            became = _dispose_failed_start(
                queue,
                lane,
                sent,
                bounds=bounds,
                on_closed=closed(on_refused),
                no_host=(no_host or {}).get(lane, ""),
            )
            if became == "refused":
                gave_up.append(lane)
            elif became:
                never_started.append(lane)
                changed.append(lane)
        # The lane cap refuses a start after its CLAIM was written, so a pass may settle the send as started before it
        # reads the refusal. The refusal is a row later than the send that proves the start failed (OMN-26673).
        for lane in sorted(cap_refused):
            row = queue.row(lane) or {}
            refused_at = (host_state or {}).get(lane)
            if (
                refused_at is None
                or row.get("state") != queue.state_done
                or row.get("start") != queue.start_started
                or not row.get("started_at")
                or refused_at[0] <= datetime.fromisoformat(str(row["started_at"]))
                or str(row.get("reason", "")).startswith(
                    (MERGED_REASON_PREFIX, ALREADY_MET_REASON_PREFIX)
                )
            ):
                continue
            if queue.reopen(
                lane,
                f"host-state: {refused_at[1]}",
                counted=False,
                start_failed=True,
            ):
                never_started.append(lane)
                changed.append(lane)
        # An end of this send takes the road of ends: a placed line whose lane crashed is opened again, never by judging.
        for lane, judged in crashes.items():
            row = queue.row(lane) or {}
            age = _age(rows[lane], "placed_at", now)
            crash_age = now - judged.at
            if (
                row.get("state") != queue.state_done
                or age is None
                or judged.at <= now - age
                or not (crash_age < lookback or lane in kept_crashes)
            ):
                continue
            send_no = judged.send_no
            reason = why.get(lane, "crashed")
            outcome = reason.removeprefix("ended-")
            ended = reason.startswith("ended-")
            ticket = _cells_named(queue.document(lane) or "")[1]
            changed.append(lane)
            if ended and _is_analysis_line(queue, lane):
                if queue.dispose(
                    lane,
                    send_no,
                    state=queue.state_done,
                    reason=f"analysis-{reason}",
                    notice=NOTICE_ENDED,
                    said=outcome,
                ):
                    closed(on_queue_ended, "queue-ended: ")(lane, ticket, outcome)
            elif int(row.get("restarts", 0)) < bounds.max_restarts:
                if reason != "crashed":
                    # A line stored before today's intake rules stays reopened and the lease loop below refuses it.
                    with contextlib.suppress(LaneQueueError):
                        if not _carry_end(queue, lane, send_no, notes.get(lane, {})):
                            continue
                if queue.dispose(
                    lane, send_no, state=queue.state_released, reason=reason, restarts=1
                ):
                    never_started.append(lane)
            else:
                refusal = f"{reason} after {int(row.get('restarts', 0)) + 1} sends"
                if queue.dispose(
                    lane,
                    send_no,
                    state=queue.state_refused,
                    reason=refusal,
                    notice=NOTICE_ENDED if ended else NOTICE_REFUSED,
                    said=outcome if ended else refusal,
                ):
                    if ended and (
                        on_queue_ended is not None or on_transition is not None
                    ):
                        closed(on_queue_ended, "queue-ended: ")(lane, ticket, outcome)
                    else:
                        _told(closed(on_refused), queue, lane, refusal)
                    gave_up.append(lane)

        # Only the rows the judging and the reopening above wrote are read again.
        reread = {
            lane
            for lane, row in rows.items()
            if row.get("started_at") and queue.unresolved(row)
        }
        for lane in {*changed, *verdicts, *crashes, *gave_up, *reread}:
            rows[lane] = queue.row(lane) or {}
        open_sends = {
            lane
            for lane, row in rows.items()
            if queue.unresolved(row)
            and row.get("started_at")
            and not str(row.get("reason", "")).startswith(
                (MERGED_REASON_PREFIX, ALREADY_MET_REASON_PREFIX)
            )
        }
        if on_transition is not None:
            for lane, row in rows.items():
                # Oldest first, one a pass: the end of a hold is never handed before the hold was accepted.
                if owed := row.get("owed"):
                    on_transition(owed_status_row(lane, owed[0]))
        take = list(queue.held_by(placer, rows))
        # An open send is read from what was stored with it, not from the text its line has now.
        others = {lane: row for lane, row in rows.items() if lane not in open_sends}
        held_lines = [_line_of(queue, lane) for lane in take] + _lines_in_flight(
            queue, others, placer, every_claim, now, settle=settle, grace=grace
        )
        tickets = {line.ticket for line in held_lines} | set(busy_tickets)
        prs = set(busy_prs).union(
            *(named_prs(line.pr, line.brief) for line in held_lines)
        )
        # Every open send keeps its ticket and its pull request busy, whatever its age, before any sibling is chosen.
        umbrella = set(queue.umbrella_tickets or ())
        for lane in open_sends:
            prs_now: tuple[str, ...] = ()
            with contextlib.suppress(LaneQueueError):
                line = _line_of(queue, lane)
                prs_now = named_prs(line.pr, line.brief)
            ticket, sent_prs = send_keys(
                rows[lane], _cells_named(queue.document(lane) or "")[1], prs_now
            )
            tickets |= {ticket} - umbrella
            prs.update(sent_prs)
        tickets -= {NO_TICKET, ""}
        already, unsettled, malformed = [], [], []
        pr_merged: list[str] = []
        pr_closed: list[str] = []
        held_draft: list[str] = []
        # First starts come first when places are chosen: a second start gets only what is left.
        second = {lane for lane, row in rows.items() if queue.second_start(row)}
        waiting = tuple(sorted(queue.pending(rows), key=lambda lane: lane in second))
        marked = [lane for lane in (*gave_up, *waiting) if queue.is_p0(lane)]
        order = places.handle(
            ModelQueuePlacesRequest(
                waiting=waiting,
                marked=marked,
                take=take,
                places=bounds.ordinary_places,
            )
        )
        # An ordinary place goes to a first start only: a second start gets only what is left.
        ahead, looked = set(order.ahead) - second, set[str]()
        for lane, reserved in order.turns:
            if (
                lane in take
                or lane in looked
                or (
                    reserved
                    and (lane in second or len(ahead) >= (bounds.ordinary_places or 0))
                )
            ):
                continue
            looked.add(lane)
            row = rows.get(lane) or {}
            if lane in open_sends:
                unsettled.append(lane)
                continue
            send_no = int(row.get("send_no", 0))
            ended_by_crash = lane in crashes and crashes[lane].send_no == send_no
            # A send stored as started stays so after its claim aged out, also when the pass that stored it died.
            if lane in claimed or (
                row.get("start") == queue.start_started and not ended_by_crash
            ):
                if queue.lease(lane, placer, send_no=send_no) and queue.complete(
                    lane, placer
                ):
                    already.append(lane)
                continue
            started = None if lane in second else _age(row, "started_at", now)
            if started is not None and started < settle:
                unsettled.append(lane)
                continue
            if gone_pr is not None and (
                gone := retire_gone_pr(queue, lane, placer, gone_pr)
            ):
                if gone.state == MERGED:
                    pr_merged.append(lane)
                else:
                    pr_closed.append(lane)
                    _told(on_refused, queue, lane, gone.reason)
                continue
            if draft_pr is not None and _repairs_draft(queue, lane, draft_pr):
                held_draft.append(lane)
                continue
            full = len(take) >= room
            try:
                line = _line_of(queue, lane)
            except LaneQueueError as exc:
                if (
                    not full
                    and queue.lease(lane, placer)
                    and queue.refuse(lane, placer, str(exc))
                ):
                    _told(on_refused, queue, lane, str(exc))
                    malformed.append(lane)
                continue
            other = second_lane_prs(line.brief)
            if not prs.isdisjoint(other) if other else line.ticket in tickets:
                places.say(
                    queue,
                    placer,
                    lane,
                    row,
                    places.held_pr if other else places.held_ticket,
                )
                continue
            if full:
                if row.get("reason") in (places.held_ticket, places.held_pr):
                    places.say(queue, placer, lane, row, "")
                continue
            if not queue.lease(lane, placer, send_no=send_no):
                continue
            if started is not None:
                queue.clear_started(lane, placer)
            take.append(lane)
            if reserved:
                ahead.add(lane)
            tickets.add(line.ticket)
            prs.update(named_prs(line.pr, line.brief), other)
        # A resumed lease of an ordinary line never starts ahead of a P0 one, nor a second start ahead of a first.
        # The ordinary places start first among the first starts.
        take.sort(
            key=lambda lane: (lane in second, lane not in ahead, lane not in marked)
        )
        # A line another lane claimed, or whose pull request merged, is finished rather than left unplaced.
        finished = {*take, *already, *pr_merged}
        p0_unplaced = tuple(
            ModelLaneQueueUnplaced(
                lane=lane,
                reason=places.not_taken(
                    queue,
                    lane,
                    refused=queue.state_refused,
                    unsettled=unsettled,
                    held_draft=held_draft,
                    full=len(take) >= room,
                    room=room,
                    now=now,
                ),
            )
            for lane in marked
            if lane not in finished
        )
        return ModelLaneQueuePlan(
            placer=placer,
            take=tuple(take),
            room=room,
            leased=len(take),
            pending=len(
                [
                    lane
                    for lane in waiting
                    if lane not in already
                    and lane not in malformed
                    and lane not in pr_merged
                    and lane not in pr_closed
                ]
            ),
            already_claimed=tuple(already),
            never_started=tuple(never_started),
            gave_up=tuple(gave_up),
            unsettled=tuple(unsettled),
            malformed=tuple(malformed),
            held_draft=tuple(held_draft),
            pr_merged=tuple(pr_merged),
            pr_closed=tuple(pr_closed),
            p0_taken=tuple(lane for lane in take if lane in marked),
            p0_unplaced=p0_unplaced,
        )


_utc_stamp = HandlerSentLines.utc_stamp
owed_status_row = HandlerSentLines.owed_status_row
_resolve_sends = HandlerSentLines.resolve_sends
_sends_to_read = HandlerSentLines.sends_to_read
_read_step = HandlerSentLines.read_step
read_step = HandlerSentLines.read_step
read_after_place = HandlerSentLines.read_after_place
_plan_old_sends = HandlerSentLines.plan_old_sends
_dispose_failed_start = HandlerSentLines.dispose_failed_start
plan_tick = HandlerSentLines.plan_tick
send_keys = HandlerSentLines.send_keys
append_requests = HandlerSentLines.append_requests
