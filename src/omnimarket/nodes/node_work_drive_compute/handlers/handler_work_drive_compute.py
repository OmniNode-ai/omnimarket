# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_work_drive_compute."""

from __future__ import annotations

from hashlib import sha256
from json import dumps

from omnimarket.nodes.node_work_drive_compute.models.model_work_drive_compute import (
    EnumChangeState,
    ModelChangeNow,
    ModelReaderNeeded,
    ModelStepDue,
    ModelWorkDriveAnswer,
    ModelWorkDriveComputeRequest,
    ModelWorkDriveComputeResult,
    ModelWorkRow,
)


def step_owner(reason: str) -> str:
    """Name who acts next for one reason word of the step."""
    if reason in ("reader_due", "claimed", "reading_unclear", "head_moved"):
        return "reader"
    if reason in (
        "no_head",
        "writer_unseen",
        "writer_not_finished",
        "refused",
        "check_red",
    ):
        return "writer"
    if reason == "writer_blocked":
        return "orchestrator"
    if reason == "held":
        return "holder"
    if reason == "change_unread":
        return "observer"
    if reason in ("read", "closed"):
        return "nobody"
    raise ValueError(f"unknown reason: {reason}")


class HandlerWorkDriveCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelWorkDriveComputeRequest,
    ) -> ModelWorkDriveComputeResult:
        reader_needed_value = reader_needed(
            rows=request.rows,
            ended_with_draft=request.ended_with_draft,
            live_head=request.now.head,
        )
        step_due_value = step_due(
            reader_needed=reader_needed_value,
            now=request.now,
        )
        step_due_value = writer_step(
            reader_needed=reader_needed_value,
            step_due=step_due_value,
            rows=request.rows,
            now=request.now,
        )
        answer_value = answer(
            reader_needed=reader_needed_value,
            step_due=step_due_value,
            now=request.now,
            repository=request.repository,
            number=request.number,
            generation=request.generation,
        )
        return ModelWorkDriveComputeResult(
            answer=answer_value,
        )


def same_revision(a: str, b: str) -> bool:
    """Whether one head is a prefix of the other."""
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return longer.startswith(shorter)


def reader_needed(
    rows: tuple[ModelWorkRow, ...],
    ended_with_draft: frozenset[str],
    live_head: str | None,
) -> ModelReaderNeeded:
    """Say whether one revision of ONE change waits for a reader nobody has claimed.

    The revision is the live head when an end row names it, else the head of the newest end row.
    """
    seen: set[tuple[str, str]] = set()
    ordered: list[ModelWorkRow] = []
    for row in sorted(rows, key=lambda r: (r.stamp, r.row_id)):
        key = (row.stamp, row.row_id)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(row)

    ends = [row for row in ordered if row.kind == "TERMINAL" and row.head is not None]
    if not ends:
        return ModelReaderNeeded(
            needed=False,
            reason="no_head",
            head=None,
            writer=None,
            since=None,
            row_id=None,
        )

    live_ends = [
        row
        for row in ends
        if live_head is not None
        and row.head is not None
        and same_revision(row.head, live_head)
    ]
    head_opt = (live_ends or ends)[-1].head
    if head_opt is None:
        return ModelReaderNeeded(
            needed=False,
            reason="no_head",
            head=None,
            writer=None,
            since=None,
            row_id=None,
        )
    head = head_opt

    head_ends: list[ModelWorkRow] = []
    for row in ends:
        if row.head is not None and same_revision(row.head, head):
            head_ends.append(row)

    writer_row = next((row for row in head_ends if row.verdict is None), None)
    if writer_row is None:
        return ModelReaderNeeded(
            needed=False,
            # A head whose newest verdict refuses it wants a repair whether or not a row names its writer.
            reason="refused" if head_ends[-1].verdict == "refused" else "writer_unseen",
            head=head,
            writer=None,
            since=None,
            row_id=None,
        )

    writer = writer_row.lane
    since = writer_row.stamp
    row_id = writer_row.row_id
    writer_head: str | None = writer_row.head

    others = [row for row in head_ends if row.lane != writer]
    verdict_rows = [row for row in others if row.verdict is not None]
    if verdict_rows:
        verdict = verdict_rows[-1].verdict
        if verdict == "accepted":
            return ModelReaderNeeded(
                needed=False,
                reason="read",
                head=writer_head,
                writer=writer,
                since=since,
                row_id=row_id,
            )
        if verdict == "refused":
            return ModelReaderNeeded(
                needed=False,
                reason="refused",
                head=writer_head,
                writer=writer,
                since=since,
                row_id=row_id,
            )
        if verdict != "incomplete":
            return ModelReaderNeeded(
                needed=False,
                reason="reading_unclear",
                head=writer_head,
                writer=writer,
                since=since,
                row_id=row_id,
            )
    elif others:
        return ModelReaderNeeded(
            needed=False,
            reason="reading_unclear",
            head=writer_head,
            writer=writer,
            since=since,
            row_id=row_id,
        )

    if writer_row.outcome == "blocked" and writer_row.outcome not in ended_with_draft:
        return ModelReaderNeeded(
            needed=False,
            reason="writer_blocked",
            head=writer_head,
            writer=writer,
            since=since,
            row_id=row_id,
        )

    if writer_row.outcome not in ended_with_draft:
        return ModelReaderNeeded(
            needed=False,
            reason="writer_not_finished",
            head=writer_head,
            writer=writer,
            since=since,
            row_id=row_id,
        )

    if any(
        row.kind == "CLAIM"
        and row.lane != writer
        and row.stamp > since
        and not row.lane_ended
        for row in ordered
    ):
        return ModelReaderNeeded(
            needed=False,
            reason="claimed",
            head=writer_head,
            writer=writer,
            since=since,
            row_id=row_id,
        )

    return ModelReaderNeeded(
        needed=True,
        reason="reader_needed",
        head=writer_head,
        writer=writer,
        since=since,
        row_id=row_id,
    )


def step_due(reader_needed: ModelReaderNeeded, now: ModelChangeNow) -> ModelStepDue:
    """Say whether the waiting reader is still due for the change as it stands now."""
    if reader_needed.reason == "no_head":
        return ModelStepDue(due=False, reason=reader_needed.reason)
    if now.state is None or now.head is None or now.holds is None or not now.fresh:
        return ModelStepDue(due=False, reason="change_unread")
    if now.state is not EnumChangeState.OPEN:
        return ModelStepDue(due=False, reason="closed")
    if reader_needed.head is None or not same_revision(now.head, reader_needed.head):
        return ModelStepDue(due=False, reason="head_moved")
    if not reader_needed.needed:
        return ModelStepDue(due=False, reason=reader_needed.reason)
    if now.holds:
        return ModelStepDue(due=False, reason="held")
    return ModelStepDue(due=True, reason="reader_due")


def lane_holds(rows: tuple[ModelWorkRow, ...]) -> bool:
    """Whether a lane's claim on the change is still running: no end of that lane since, and its process not seen dead."""
    ends: dict[str, str] = {}
    for row in rows:
        if row.kind == "TERMINAL":
            ends[row.lane] = max(row.stamp, ends.get(row.lane, ""))
    return any(
        row.kind == "CLAIM"
        and not row.lane_ended
        and not (row.lane in ends and row.stamp <= ends[row.lane])
        for row in rows
    )


def writer_step(
    reader_needed: ModelReaderNeeded,
    step_due: ModelStepDue,
    rows: tuple[ModelWorkRow, ...],
    now: ModelChangeNow,
) -> ModelStepDue:
    """Say whether the change as it stands waits for a writer: a refused head, or a ready change's red required check."""
    readable = (
        now.state is EnumChangeState.OPEN
        and now.head is not None
        and now.holds is not None
        and now.fresh
    )
    if not readable:
        return step_due
    if step_due.reason == "refused":
        reason = "refused"
    elif (
        # A draft's required checks are red until it is marked ready, so only a ready change's red wants a writer.
        now.draft is False
        and now.required_red
        and reader_needed.reason != "writer_blocked"
    ):
        reason = "check_red"
    else:
        return step_due
    if now.holds:
        return ModelStepDue(due=False, reason="held")
    if lane_holds(rows):
        return ModelStepDue(due=False, reason="claimed")
    return ModelStepDue(due=True, reason=reason)


def answer(
    reader_needed: ModelReaderNeeded,
    step_due: ModelStepDue,
    now: ModelChangeNow,
    repository: str,
    number: int,
    generation: int,
) -> ModelWorkDriveAnswer:
    """Join the two answers, name the owner and name the obligation of a read head: a writer's or a reader's."""
    owner = step_owner(step_due.reason)
    obligation_id = None
    if now.head is not None:
        kind = "writer" if step_due.due and owner == "writer" else "reader"
        facts = [repository, number, now.head, kind, generation]
        text = dumps(facts, separators=(",", ":"), ensure_ascii=False)
        obligation_id = sha256(text.encode("utf-8")).hexdigest()
    return ModelWorkDriveAnswer(
        reader=reader_needed,
        step=step_due,
        owner=owner,
        obligation_id=obligation_id,
    )
