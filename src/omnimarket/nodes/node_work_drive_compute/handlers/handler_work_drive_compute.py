# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_work_drive_compute."""

from __future__ import annotations

from hashlib import sha256
from json import dumps

from omnimarket.models.work_drive.model_work_drive_steps import (
    READER_LANE_PREFIX,
    WRITER_LANE_PREFIX,
)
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
        return "writer"
    if reason == "held":
        return "holder"
    if reason == "change_unread":
        return "observer"
    if reason == "author_unread":
        return "observer"
    if reason in ("head_unread", "row_names_step"):
        return "orchestrator"
    if reason in (
        "read",
        "closed",
        "accepted_by_record",
        "author_not_ours",
        "repository_left_out",
        "left_out_by_decision",
    ):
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
            block_cleared_at=request.block_cleared_at,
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
        step_due_value = owner_rule(request, step_due_value)
        answer_value = answer(
            reader_needed=reader_needed_value,
            step_due=step_due_value,
            now=request.now,
            repository=request.repository,
            number=request.number,
            generation=request.generation,
            rows=request.rows,
        )
        answer_value = answer_value.model_copy(
            update={"accepted_head": accepted_head(request)}
        )
        return ModelWorkDriveComputeResult(
            answer=answer_value,
        )


def same_revision(a: str, b: str) -> bool:
    """Whether one head is a prefix of the other."""
    return a.startswith(b) or b.startswith(a)


def ends_block(
    row: ModelWorkRow, block: ModelWorkRow, earlier: tuple[ModelWorkRow, ...]
) -> bool:
    """Whether a later end row ends the block: a writer's end that is not blocked, or a verdict on a newer head.

    A writer's end is the blocked lane's own, the program's writer's, or one that brings a head no earlier end
    named; a reading without a verdict ends nothing.
    """
    if row.outcome == "blocked":
        return False
    new_head = row.head is not None and not any(
        prior.kind == "TERMINAL"
        and prior.head is not None
        and same_revision(prior.head, row.head)
        for prior in earlier
    )
    if row.verdict is not None:
        return new_head
    if row.lane.startswith(READER_LANE_PREFIX):
        return False
    if row.lane.startswith(WRITER_LANE_PREFIX):
        return True
    return row.lane == block.lane or new_head


def reader_needed(
    rows: tuple[ModelWorkRow, ...],
    ended_with_draft: frozenset[str],
    live_head: str | None,
    block_cleared_at: str | None = None,
) -> ModelReaderNeeded:
    """Say whether one revision of ONE change waits for a reader nobody has claimed.

    The revision is the live head when an end row names it, else the head of the newest end row.
    """
    ordered = sorted(rows, key=lambda r: (r.stamp, r.row_id))
    block_index = next(
        (
            index
            for index in range(len(ordered) - 1, -1, -1)
            if ordered[index].kind == "TERMINAL" and ordered[index].outcome == "blocked"
        ),
        None,
    )
    if block_index is not None:
        block = ordered[block_index]
        cleared = block_cleared_at is not None and block_cleared_at > block.stamp
        ended = any(
            ordered[index].kind == "TERMINAL"
            and ends_block(ordered[index], block, tuple(ordered[:index]))
            for index in range(block_index + 1, len(ordered))
        )
        if not cleared and not ended:
            return ModelReaderNeeded(
                needed=False,
                reason="writer_blocked",
                head=live_head or block.head,
                writer=block.lane,
                since=block.stamp,
                row_id=block.row_id,
            )

    if live_head is not None and not any(
        row.kind == "TERMINAL"
        and row.head is not None
        and same_revision(row.head, live_head)
        for row in ordered
    ):
        unclear = [
            row for row in ordered if row.kind == "TERMINAL" and row.head_unclear
        ]
        if unclear and not any(
            row.kind == "TERMINAL" and row.head is not None
            for row in ordered[ordered.index(unclear[-1]) + 1 :]
        ):
            return ModelReaderNeeded(
                needed=False,
                reason="head_unread",
                head=live_head,
                writer=None,
                since=None,
                row_id=None,
            )
        if any(
            (row.kind == "TERMINAL" and row.head is not None) or row.kind == "CLAIM"
            for row in ordered
        ) and not lane_holds(rows):
            return ModelReaderNeeded(
                needed=True,
                reason="reader_needed",
                head=live_head,
                writer=None,
                since=ordered[-1].stamp if ordered else None,
                row_id=None,
            )

    ends = [
        (row.head, row)
        for row in ordered
        if row.kind == "TERMINAL" and row.head is not None
    ]
    if not ends:
        return ModelReaderNeeded(
            needed=False,
            reason="no_head",
            head=None,
            writer=None,
            since=None,
            row_id=None,
        )

    live_heads = [
        end_head
        for end_head, _ in ends
        if live_head is not None and same_revision(end_head, live_head)
    ]
    head = live_heads[-1] if live_heads else ends[-1][0]
    head_ends = [row for end_head, row in ends if same_revision(end_head, head)]
    # A blocked row still here was cleared: where another lane's row can stand as the writer, it does.
    if any(row.verdict is None and row.outcome != "blocked" for row in head_ends):
        head_ends = [
            row
            for row in head_ends
            if row.verdict is not None or row.outcome != "blocked"
        ]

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
            refusing = verdict_rows[-1]
            lifting = [
                row
                for row in head_ends
                if row.lane != refusing.lane
                and (row.stamp, row.row_id) > (refusing.stamp, refusing.row_id)
                and row.outcome in ended_with_draft
            ]
            if not lifting:
                return ModelReaderNeeded(
                    needed=False,
                    reason="refused",
                    head=writer_head,
                    writer=writer,
                    since=since,
                    row_id=row_id,
                )
            needs = lifting[-1].needs
            if needs == "writer":
                return ModelReaderNeeded(
                    needed=False,
                    reason="refused",
                    head=writer_head,
                    writer=writer,
                    since=since,
                    row_id=row_id,
                )
            if needs is not None and needs != "reader":
                return ModelReaderNeeded(
                    needed=False,
                    reason="row_names_step",
                    head=writer_head,
                    writer=writer,
                    since=since,
                    row_id=row_id,
                )
        elif verdict != "incomplete":
            return ModelReaderNeeded(
                needed=False,
                reason="reading_unclear",
                head=writer_head,
                writer=writer,
                since=since,
                row_id=row_id,
            )
    elif others and writer_row.outcome != "blocked":
        return ModelReaderNeeded(
            needed=False,
            reason="reading_unclear",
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
    if reader_needed.head is None:
        return ModelStepDue(due=False, reason=reader_needed.reason)
    if now.state is None or now.head is None or now.holds is None or not now.fresh:
        return ModelStepDue(due=False, reason="change_unread")
    if now.state is not EnumChangeState.OPEN:
        return ModelStepDue(due=False, reason="closed")
    if not same_revision(now.head, reader_needed.head):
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


def change_keys(repository: str, number: int) -> frozenset[str]:
    """The two ways a record may name one change: with the repository's short name and with its full name."""
    short = repository.rsplit("/", 1)[-1]
    return frozenset({f"{short}#{number}", f"{repository}#{number}"})


def accepted_head(request: ModelWorkDriveComputeRequest) -> str | None:
    """The head the record names as accepted for this change, the last one where it names several."""
    keys = change_keys(request.repository, request.number)
    found = None
    for entry in request.accepted_heads:
        change, _, head = entry.partition("@")
        if change in keys and head:
            found = head
    return found


def owner_rule(
    request: ModelWorkDriveComputeRequest, step_due: ModelStepDue
) -> ModelStepDue:
    """Take out of the plan what is not ours to move: left out by name, another's change, or an accepted head.

    A left-out repository or change is named whatever its step. The author and the accepted head are asked
    only of a due step, so every other change keeps the reason it had.
    """
    repository = request.repository
    if {repository, repository.rsplit("/", 1)[-1]} & request.left_out_repositories:
        return ModelStepDue(due=False, reason="repository_left_out")
    if change_keys(repository, request.number) & request.left_out_changes:
        return ModelStepDue(due=False, reason="left_out_by_decision")
    if not step_due.due:
        return step_due
    if request.planned_authors is not None:
        if not request.now.author:
            return ModelStepDue(due=False, reason="author_unread")
        if request.now.author not in request.planned_authors:
            return ModelStepDue(due=False, reason="author_not_ours")
    accepted = accepted_head(request)
    head = request.now.head
    if accepted and head and same_revision(head, accepted):
        return ModelStepDue(due=False, reason="accepted_by_record")
    return step_due


def answer(
    reader_needed: ModelReaderNeeded,
    step_due: ModelStepDue,
    now: ModelChangeNow,
    repository: str,
    number: int,
    generation: int,
    rows: tuple[ModelWorkRow, ...] = (),
) -> ModelWorkDriveAnswer:
    """Join the two answers, name the owner and name the obligation of a read head: a writer's or a reader's."""
    owner = step_owner(step_due.reason)
    obligation_id = None
    if now.head is not None:
        kind = "writer" if step_due.due and owner == "writer" else "reader"
        facts = [repository, number, now.head, kind, generation]
        text = dumps(facts, separators=(",", ":"), ensure_ascii=False)
        obligation_id = sha256(text.encode("utf-8")).hexdigest()
    blocker = None
    if step_due.reason == "writer_blocked" and reader_needed.row_id is not None:
        for row in rows:
            if row.row_id == reader_needed.row_id:
                blocker = row.blocker
                break
    return ModelWorkDriveAnswer(
        reader=reader_needed,
        step=step_due,
        owner=owner,
        obligation_id=obligation_id,
        blocker=blocker,
    )
