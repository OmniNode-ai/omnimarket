# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Store one queue line for each due step, while the placing switch is on.

handle takes the steps of one pass. With the switch off nothing is stored. With it on, each due step of a change the
window's rows name becomes one line on the fill's queue, named by its change, head and kind: a name already stored is
never written again, and a change with a line still waiting gets no second one. The fill places the lines under its own
limits of hosts and lanes. A change no rule places is answered as an exception.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.work_drive.model_work_drive_steps import (
    READER_LANE_PREFIX,
    WRITER_LANE_PREFIX,
    ModelWorkDriveStep,
    ModelWorkDriveSteps,
)
from omnimarket.nodes.node_work_drive_queue_effect.container.container_work_drive_queue import (
    CONTRACT_SECTION,
    HEAD_DELIVERS_SOURCE,
    LANE_LINE,
    LEASE_TTL,
    QUEUE_STORE_SOURCE,
    SPLIT_LINES,
    UMBRELLA_TICKETS,
    WORK_QUEUE,
)
from omnimarket.nodes.node_work_drive_queue_effect.models.model_work_drive_queued import (
    ModelWorkDriveCriteria,
    ModelWorkDriveException,
    ModelWorkDriveQueueBounds,
    ModelWorkDriveQueued,
    ModelWorkDriveStoredLine,
)
from omnimarket.nodes.node_work_drive_queue_effect.protocols.protocol_work_queue import (
    ProtocolWorkQueue,
)

_NODE = "node_work_drive_queue_effect"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_CLOSED = frozenset({"done", "refused"})
_HEAD_CHARS = 8

_READER_TASK = (
    "Accept each delivered binding of contracts/{ticket}.yaml, under your own lane name and never the name in "
    "proposed_by, when its check passes at the head and fails on the merge base, and one fault for each clause of the "
    "criterion and one for each caller, planted on a line the change added or edited, turns a test red. Refuse only for "
    "a defect present at the head, or a fault that stays green on a changed line a real caller can reach, with one "
    "sentence saying what a user or a program would see. A head that has moved since is read as it is now."
)
_NO_RULE = {
    "writer_blocked": "the writer ended blocked and no typed cell says the blocker was answered",
    "reading_unclear": "a reading of this head has no verdict the rules know",
}


def _bounds() -> ModelWorkDriveQueueBounds:
    return ModelWorkDriveQueueBounds.model_validate(
        CONTRACT_SECTION(_NODE, "work_drive_queue")
    )


def _raised(
    step: ModelWorkDriveStep, reason: str, detail: str
) -> ModelWorkDriveException:
    return ModelWorkDriveException(
        repository=step.repository,
        number=step.number,
        head=step.head,
        reason=reason,
        detail=detail,
    )


def _ended_without_result(
    row: dict[str, Any], now: datetime, ended_after: timedelta
) -> bool:
    if row.get("state") == "refused":
        return True
    placed = row.get("placed_at")
    return bool(
        row.get("state") == "done"
        and placed
        and now - datetime.fromisoformat(str(placed)) > ended_after
    )


def _reader_lane(repo: str, number: int, head: str) -> str:
    """The second reader's lane of one change and head; the -v ending is what the queue reads as an acceptance line."""
    return (
        f"{READER_LANE_PREFIX}{repo.replace('_', '-')}-{number}-{head[:_HEAD_CHARS]}-v"
    )


def _writer_lane(repo: str, number: int, head: str) -> str:
    """The writer's lane of one change and head."""
    return f"{WRITER_LANE_PREFIX}{repo.replace('_', '-')}-{number}-{head[:_HEAD_CHARS]}"


def _proof_lines(
    ticket: str, labels: Sequence[str], criteria: Sequence[str]
) -> list[str]:
    """The ticket's criteria as quoted lines and the labels the line proves; the queue door reads both."""
    lines: list[str] = []
    if criteria:
        lines.append(f"ticket-criteria: {ticket}")
        lines.extend(f"> {' '.join(text.split())}" for text in criteria)
    if labels:
        lines.append(f"proves: {', '.join(labels)}")
    return lines


def _reader_brief(
    lane: str,
    ticket: str,
    pr: str,
    head: str,
    read_at: str,
    labels: Sequence[str],
    criteria: Sequence[str] = (),
) -> str:
    """The brief of a second reading; ``labels`` are named where the caller read the ticket contract."""
    lines = [
        f"# Brief: {lane} ({ticket})",
        f"Read at: {read_at}",
        "Lane kind: review-readiness",
        "Exclusion: reads one draft as its second lane; marks nothing ready, arms nothing, merges nothing",
        "kind: code\nlab-task: test-run",
        f"continues-pr={pr}",
        f"Task: the draft {pr} at head {head} waits for a second reader from another lane. "
        + _READER_TASK.format(ticket=ticket),
    ]
    return "\n".join([*lines, *_proof_lines(ticket, labels, criteria)])


def _writer_brief(
    lane: str,
    ticket: str,
    pr: str,
    head: str,
    read_at: str,
    reason: str,
    red_contexts: Sequence[str],
    labels: Sequence[str],
    criteria: Sequence[str] = (),
) -> str:
    """The brief of a writer for a refused head or a red required check."""
    if reason == "refused":
        problem = (
            f"a second reader refused head {head[:10]} of {pr} and no worker holds it."
        )
        do = "Read the refusing row and its report, repair the ground it names on the change's own branch"
    else:
        named = ", ".join(red_contexts) or "unnamed in the reading"
        problem = f"a required check is red at head {head[:10]} of {pr} and no worker holds it. Failing: {named}."
        do = (
            "Read each failing job log and fix this change's own failure at its cause; a check that also fails on "
            "unchanged base code is a shared fault to name with file and line"
        )
    lines = [
        f"# Brief: {lane} ({ticket})",
        f"Read at: {read_at}",
        "Rules: push only to this change's branch; keep it a draft; mark nothing ready, arm nothing, merge nothing.",
        "kind: code",
        f"continues-pr={pr}",
        f"Problem: {problem}",
        f"Do: {do}. Push once and report the new head.",
        f"Falsifier: at head {head[:10]} the problem stands; at the new head it does not.",
    ]
    return "\n".join([*lines, *_proof_lines(ticket, labels, criteria)])


def _queue_line(lane: str, ticket: str, repo: str, pr: str, brief: str) -> str:
    """One line of the fill's queue, on any lab host, with the queue's own default worker model."""
    return str(
        LANE_LINE(
            lane=lane, ticket=ticket, repo=repo, host="lab", pr=pr, brief=brief
        ).raw
    )


def _live_queue() -> ProtocolWorkQueue:
    """The fill's own queue over its shared store; the lab fill-tick places what it holds."""
    queue: ProtocolWorkQueue = WORK_QUEUE(
        store=QUEUE_STORE_SOURCE(process_environment()),
        now=lambda: datetime.now(UTC),
        lease_ttl_seconds=LEASE_TTL,
    )
    return queue


def _statements(contract_text: str, labels: tuple[str, ...]) -> tuple[str, ...]:
    data = yaml.safe_load(contract_text)
    found: dict[str, str] = {}
    for requirement in data.get("requirements") or ():
        for item in requirement.get("acceptance") or ():
            if isinstance(item, Mapping) and str(item.get("id", "")).upper() in labels:
                found[str(item["id"]).upper()] = str(item.get("statement", ""))
    return tuple(found[label] for label in labels if found.get(label))


def _criteria_reader(
    environ: Mapping[str, str] | None = None,
) -> Callable[[str, str, str], ModelWorkDriveCriteria]:
    """Name the delivered labels at a head and read their statements from the same contract in the local clone."""
    declared = process_environment() if environ is None else environ
    root = Path(declared.get("OMNI_HOME", ""))
    timeout = _bounds().git_timeout_seconds
    delivers = HEAD_DELIVERS_SOURCE(
        declared, root, timeout, declared.get("ONEX_PR_WATCHER_STATE", "")
    )

    def read(pr: str, ticket: str, head: str) -> ModelWorkDriveCriteria:
        named = delivers(pr, ticket)
        if not named.labels:
            return ModelWorkDriveCriteria(unread=named.unread)
        command = [
            "git",
            "-C",
            str(root / pr.partition("#")[0]),
            "show",
            f"{head}:contracts/{ticket}.yaml",
        ]
        try:
            shown = subprocess.run(
                command, capture_output=True, text=True, timeout=timeout, check=True
            )
            criteria = _statements(shown.stdout, named.labels)
        except (
            OSError,
            subprocess.SubprocessError,
            yaml.YAMLError,
            AttributeError,
            ValueError,
        ) as exc:
            return ModelWorkDriveCriteria(unread=f"contract {type(exc).__name__}")
        if not criteria:
            return ModelWorkDriveCriteria(unread="the contract states no criterion")
        return ModelWorkDriveCriteria(labels=named.labels, criteria=criteria)

    return read


class HandlerWorkDriveQueue:
    """Read the queue once, store the lines the due steps want, answer what was stored, left and raised."""

    def __init__(
        self,
        *,
        open_queue: Callable[[], ProtocolWorkQueue] = _live_queue,
        umbrella_tickets: Callable[[], Collection[str]] = UMBRELLA_TICKETS,
        open_criteria: Callable[[], Callable[[str, str, str], ModelWorkDriveCriteria]]
        | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._open_queue = open_queue
        self._umbrella_tickets = umbrella_tickets
        self._open_criteria = open_criteria or _criteria_reader
        self._clock = clock

    def handle(self, request: ModelWorkDriveSteps) -> ModelWorkDriveQueued:
        worked = [step for step in request.changes if step.named_in_rows]
        raised = [
            _raised(step, step.reason, _NO_RULE[step.reason])
            for step in worked
            if step.reason in _NO_RULE
        ]
        due = sorted(
            (step for step in worked if step.due),
            key=lambda s: (s.since or "", s.repository, s.number),
        )

        def answer(**fields: Any) -> ModelWorkDriveQueued:
            return ModelWorkDriveQueued(
                made_at=request.made_at,
                placing=request.placing,
                exceptions=tuple(raised),
                **fields,
            )

        if not request.placing:
            return answer(skipped={"switch_off": len(due)} if due else {})
        if not due:
            return answer()
        try:
            queue = self._open_queue()
            rows = queue.rows()
            documents = queue.documents()
            umbrella = frozenset(self._umbrella_tickets())
            read_criteria = self._open_criteria()
        except (
            Exception
        ) as exc:  # the queue store and the settings store raise their own kinds
            return answer(unread=f"unread: {type(exc).__name__}")

        waiting: set[str] = set()
        for lane, row in rows.items():
            if row.get("state") not in _CLOSED:
                cells = documents.get(lane, "").split("\t")
                if len(cells) > 4:
                    waiting.add(cells[4])
        # A job is alive while its lane's CLAIM is open, or while its stored line still waits in the queue.
        alive = set(request.live_job_lanes) | {
            lane
            for lane, row in rows.items()
            if row.get("state") not in _CLOSED
            and lane.startswith((READER_LANE_PREFIX, WRITER_LANE_PREFIX))
        }
        now = self._clock()
        bounds = _bounds()
        ended_after = timedelta(seconds=bounds.ended_after_seconds)
        stored: list[ModelWorkDriveStoredLine] = []
        skipped: dict[str, int] = {}

        def left(why: str) -> None:
            skipped[why] = skipped.get(why, 0) + 1

        for step in due:
            if step.head is None or step.obligation_id is None:
                raised.append(_raised(step, "no_head", "a due step names no head"))
                continue
            if step.owner == "writer" and step.refusals >= bounds.refusal_limit:
                raised.append(
                    _raised(step, "refused_twice", f"{step.refusals} refusals")
                )
                continue
            if step.ticket is None:
                raised.append(_raised(step, "no_ticket", "the title names no ticket"))
                continue
            if step.ticket in umbrella:
                raised.append(
                    _raised(step, "umbrella_ticket", f"{step.ticket} is an umbrella")
                )
                continue
            repo = step.repository.rsplit("/", 1)[-1]
            pr = f"{repo}#{step.number}"
            lane_of = _reader_lane if step.owner == "reader" else _writer_lane
            lane = lane_of(repo, step.number, step.head)
            if lane in documents:
                if _ended_without_result(rows.get(lane, {}), now, ended_after):
                    raised.append(
                        _raised(step, "ended_without_result", f"{lane} is closed")
                    )
                else:
                    left("already_stored")
                continue
            if pr in waiting:
                left("change_already_queued")
                continue
            if (
                request.max_jobs_alive is not None
                and len(alive) + len(stored) >= request.max_jobs_alive
            ):
                left("alive_limit")
                continue
            if len(stored) >= request.max_lines_per_pass:
                left("pass_limit")
                continue
            proven = read_criteria(pr, step.ticket, step.head)
            if not proven.labels:
                raised.append(
                    _raised(step, "no_delivered_criterion", proven.unread or pr)
                )
                continue
            read_at = request.made_at.astimezone(UTC).strftime(_STAMP)
            brief = (
                _reader_brief(
                    lane,
                    step.ticket,
                    pr,
                    step.head,
                    read_at,
                    proven.labels,
                    proven.criteria,
                )
                if step.owner == "reader"
                else _writer_brief(
                    lane,
                    step.ticket,
                    pr,
                    step.head,
                    read_at,
                    step.reason,
                    step.red_contexts,
                    proven.labels,
                    proven.criteria,
                )
            )
            taken, refused = SPLIT_LINES(
                _queue_line(lane, step.ticket, repo, pr, brief),
                require_read_at=True,
                umbrella_tickets=umbrella,
            )
            if refused:
                raised.append(_raised(step, "intake_refused", refused[0].reason))
                continue
            queue.enqueue_documents(taken)
            waiting.add(pr)
            stored.append(
                ModelWorkDriveStoredLine(
                    lane=lane,
                    repository=step.repository,
                    number=step.number,
                    head=step.head,
                    reason=step.reason,
                    ticket=step.ticket,
                    obligation_id=step.obligation_id,
                )
            )
        return answer(stored=tuple(stored), skipped=skipped)

    async def handle_async(self, request: ModelWorkDriveSteps) -> ModelWorkDriveQueued:
        """handle blocks on the queue store, so the runtime's loop runs it on a worker thread."""
        return await asyncio.to_thread(self.handle, request)


__all__: list[str] = ["HandlerWorkDriveQueue"]
