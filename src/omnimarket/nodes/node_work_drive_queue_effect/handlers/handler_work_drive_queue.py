# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Send one delegation request for each due step, while the placing switch is on.

handle takes the steps of one pass. With the switch off nothing is sent. With it on, each due step of a change the
window's rows name becomes one delegation request with its kind of work, inputs, done test and limits. The request pins
no backend and no model: the delegation routing record picks both. A kind of work the contract does not declare, and a
task class the routing record answers no route for, are named exceptions; no queue line is stored and no worker is
started for them. A job is named by its change, head and kind of owner and is recorded as sent on the fill's queue store,
outside the queue's index, so no placer ever reads it: a try already recorded is never sent again. A step still due
after a try's bound gets the next try; the last try pins the backend the step list names, and a
name that is empty or that the routing record does not resolve is an exception. A change no rule places is answered as an exception.
No job is sent past the step list's limit on jobs alive at once: the open CLAIM lanes of the work drive, the waiting
queue lines of the same names, and the sent jobs of steps still due and inside their bound count against it.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import NAMESPACE_URL, uuid5

import yaml
from omnibase_core.enums.enum_delegation_routing_order_refusal import (
    EnumDelegationRoutingOrderRefusal,
)
from omnibase_core.models.delegation.model_delegation_routing_order_answer import (
    ModelDelegationRoutingOrderAnswer,
)
from omnibase_core.models.delegation.model_delegation_routing_order_request import (
    ModelDelegationRoutingOrderRequest,
)

from omnimarket.handlers.process_environment import process_environment
from omnimarket.handlers.routing import routing_tiers_path
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    EnumDelegationBackendSurface,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.work_drive.model_work_drive_steps import (
    READER_LANE_PREFIX,
    WRITER_LANE_PREFIX,
    ModelWorkDriveStep,
    ModelWorkDriveSteps,
)
from omnimarket.nodes.node_work_drive_queue_effect.container.container_work_drive_queue import (
    CONTRACT_SECTION,
    HEAD_DELIVERS_SOURCE,
    LEASE_TTL,
    QUEUE_STORE_SOURCE,
    ROUTE_READER,
    UMBRELLA_TICKETS,
    WORK_QUEUE,
)
from omnimarket.nodes.node_work_drive_queue_effect.models.model_planner_delegation_request import (
    ModelPlannerDelegationRequest,
)
from omnimarket.nodes.node_work_drive_queue_effect.models.model_work_drive_queued import (
    ModelWorkDriveCriteria,
    ModelWorkDriveException,
    ModelWorkDriveJobKind,
    ModelWorkDriveQueueBounds,
    ModelWorkDriveQueued,
    ModelWorkDriveSentJob,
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
_WRITER_TASK = {
    "refused": (
        "A second reader refused head {head} of {pr}. Read the refusing row and its report and repair the ground it "
        "names on the change's own branch. Push once and report the new head."
    ),
    "check_red": (
        "A required check is red at head {head} of {pr}. Failing: {red}. Read each failing job log and fix this "
        "change's own failure at its cause; a check that also fails on unchanged base code is a shared fault to name "
        "with file and line. Push once and report the new head."
    ),
}
_NO_RULE = {
    "writer_blocked": "an end row says blocked; no reader and no writer until a writer's later end, a verdict on a newer head or an orchestrator row naming the change",
    "reading_unclear": "a reading of this head has no verdict the rules know",
    "head_unread": "the end row names several heads and none can be told",
    "row_names_step": "the row that lifted the refusal names a step no rule takes",
}
_RULES = "Keep the change a draft. Mark nothing ready, arm nothing, merge nothing."


def _bounds() -> ModelWorkDriveQueueBounds:
    return ModelWorkDriveQueueBounds.model_validate(
        CONTRACT_SECTION(_NODE, "work_drive_queue")
    )


def _job_kinds() -> dict[str, ModelWorkDriveJobKind]:
    """The kinds of work the contract declares, keyed by the reason word of a due step."""
    return {
        reason: ModelWorkDriveJobKind.model_validate(declared)
        for reason, declared in cast(
            "Mapping[str, object]", CONTRACT_SECTION(_NODE, "work_drive_jobs")
        ).items()
    }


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
    row: Mapping[str, Any], now: datetime, ended_after: timedelta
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
    """The second reader's name of one change and head; the fill's queue names its reader lines the same way."""
    return (
        f"{READER_LANE_PREFIX}{repo.replace('_', '-')}-{number}-{head[:_HEAD_CHARS]}-v"
    )


def _writer_lane(repo: str, number: int, head: str) -> str:
    """The writer's name of one change and head."""
    return f"{WRITER_LANE_PREFIX}{repo.replace('_', '-')}-{number}-{head[:_HEAD_CHARS]}"


def _route_refusal(
    read_route: Callable[[str], ModelDelegationRoutingOrderAnswer], task_type: str
) -> tuple[str, str] | None:
    """The named refusal and its detail when the routing record gives ``task_type`` no route, else None.

    ``NOT_LAB_FIRST`` is not a missing route: the record declares a chain for the class and it opens on another rung
    (``code_review`` opens on a harness rung), so the record's choice stands.
    """
    try:
        answer = read_route(task_type)
    except Exception as exc:  # the reader, its bus and the store raise their own kinds
        return "route_unread", f"{task_type}: {type(exc).__name__}: {exc}"
    if (
        answer.refusal is None
        or answer.refusal is EnumDelegationRoutingOrderRefusal.NOT_LAB_FIRST
    ):
        return None
    return f"route_{answer.refusal.value.lower()}", f"{task_type}: {answer.detail}"


def _declared_backend(backend_id: str) -> Collection[str] | None:
    """The task classes the routing record's backend ``backend_id`` serves, or None when it declares no such backend."""
    overlay = routing_tiers_path.load_delegation_routing_overlay()
    backend = overlay.backend_by_id().get(backend_id)
    return None if backend is None else backend.capabilities


def _pin_refusal(
    read_backend: Callable[[str], Collection[str] | None],
    backend_id: str,
    task_type: str,
) -> tuple[str, str] | None:
    """The named refusal of a last try whose backend name the routing record does not resolve, else None."""
    try:
        served = read_backend(backend_id)
    except Exception as exc:  # the store raises its own kinds
        return "route_unread", f"{backend_id}: {type(exc).__name__}: {exc}"
    if served is None or task_type not in served:
        return (
            "route_pin_unresolved",
            f"the routing record declares no backend {backend_id} for {task_type}",
        )
    return None


def _try_key(job: str, attempt: int) -> str:
    """The record name of one try; the first try carries the job's own name."""
    return job if attempt == 1 else f"{job}#{attempt}"


def _delegation_request(
    step: ModelWorkDriveStep,
    kind: ModelWorkDriveJobKind,
    *,
    job: str,
    pr: str,
    ticket: str,
    head: str,
    read_at: str,
    proven: ModelWorkDriveCriteria,
    attempt: int,
    backend_id: str,
) -> ModelDelegateSkillRequest:
    """One planner job as one delegation request: kind of work, inputs, done test and limits; no backend, no model."""
    red = ", ".join(step.red_contexts) or "unnamed in the reading"
    task = (
        f"The draft {pr} at head {head} waits for a second reader. "
        + _READER_TASK.format(ticket=ticket)
        if step.owner == "reader"
        else _WRITER_TASK[step.reason].format(head=head, pr=pr, red=red)
    )
    done_test = kind.done_test.format(
        head=head, pr=pr, ticket=ticket, labels=", ".join(proven.labels)
    )
    inputs = {
        "change": pr,
        "repository": step.repository,
        "head": head,
        "ticket": ticket,
        "reason": step.reason,
        "read_at": read_at,
        "red_checks": ", ".join(step.red_contexts),
    }
    limits = f"max_tokens={kind.max_tokens} timeout_seconds={kind.timeout_seconds}"
    prompt = "\n".join(
        [
            f"Kind of work: {kind.kind_of_work}",
            "Inputs:",
            *(f"- {name}: {value}" for name, value in inputs.items() if value),
            f"Task: {task}",
            f"Done test: {done_test}",
            "Criteria of the ticket that this change delivers:",
            *(f"> {' '.join(text.split())}" for text in proven.criteria),
            f"Limits: {limits}. {_RULES}",
        ]
    )
    return ModelPlannerDelegationRequest(
        prompt=prompt,
        task_type=kind.task_type,
        source="claude-code",
        wait=False,
        max_tokens=kind.max_tokens,
        requested_timeout_seconds=kind.timeout_seconds,
        correlation_id=uuid5(NAMESPACE_URL, f"{_NODE}:{_try_key(job, attempt)}"),
        backend_id=backend_id or None,
        metadata={
            "planner_job": job,
            "obligation_id": step.obligation_id or "",
            "kind_of_work": kind.kind_of_work,
            **inputs,
            "done_test": done_test,
            "limits": limits,
            "attempt": str(attempt),
            "last_rung": "true" if backend_id else "false",
        },
    )


def _live_route(task_type: str) -> ModelDelegationRoutingOrderAnswer:
    """The delegation routing record's answer for one task class on the internal surface, with no pin lifted."""
    answer: ModelDelegationRoutingOrderAnswer = ROUTE_READER(
        ModelDelegationRoutingOrderRequest(
            task_class=task_type,
            tenant_slug=None,
            surface=EnumDelegationBackendSurface.INTERNAL.value,
            pin_lifted=False,
        )
    )
    return answer


def _live_queue() -> ProtocolWorkQueue:
    """The fill's own queue over its shared store, where sent jobs are recorded."""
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
    """Read the queue once, send one delegation request per due step, answer what was sent, left and raised."""

    def __init__(
        self,
        *,
        open_queue: Callable[[], ProtocolWorkQueue] = _live_queue,
        umbrella_tickets: Callable[[], Collection[str]] = UMBRELLA_TICKETS,
        open_criteria: Callable[[], Callable[[str, str, str], ModelWorkDriveCriteria]]
        | None = None,
        read_route: Callable[[str], ModelDelegationRoutingOrderAnswer] = _live_route,
        read_backend: Callable[[str], Collection[str] | None] = _declared_backend,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._open_queue = open_queue
        self._umbrella_tickets = umbrella_tickets
        self._open_criteria = open_criteria or _criteria_reader
        self._read_route = read_route
        self._read_backend = read_backend
        self._clock = clock

    def handle(
        self, request: ModelWorkDriveSteps
    ) -> (
        ModelWorkDriveQueued
        | tuple[ModelWorkDriveQueued | ModelDelegateSkillRequest, ...]
    ):
        worked = [step for step in request.changes if step.named_in_rows]
        raised = [
            _raised(step, step.reason, _NO_RULE[step.reason])
            for step in (*worked, *request.blocked)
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
            kinds = _job_kinds()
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
        now = self._clock()
        bounds = _bounds()
        ended_after = timedelta(seconds=bounds.ended_after_seconds)
        sent: list[ModelWorkDriveSentJob] = []
        requests: list[ModelDelegateSkillRequest] = []
        skipped: dict[str, int] = {}
        refused_routes: dict[str, tuple[str, str] | None] = {}

        def left(why: str) -> None:
            skipped[why] = skipped.get(why, 0) + 1

        alive: set[str] = set(request.live_job_lanes)
        for lane_name, row in rows.items():
            if row.get("state") not in _CLOSED and (
                lane_name.startswith(READER_LANE_PREFIX)
                or lane_name.startswith(WRITER_LANE_PREFIX)
            ):
                alive.add(lane_name)
        for step in due:
            if step.head is None:
                continue
            lane_of = _reader_lane if step.owner == "reader" else _writer_lane
            lane = lane_of(step.repository.rsplit("/", 1)[-1], step.number, step.head)
            newest: Mapping[str, Any] | None = None
            for number in range(1, bounds.max_tries + 1):
                found = queue.row(_try_key(lane, number))
                if found is None:
                    break
                newest = found
            if (
                newest is not None
                and newest.get("state") == "done"
                and not _ended_without_result(newest, now, ended_after)
            ):
                alive.add(lane)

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
            kind = kinds.get(step.reason)
            if kind is None:
                raised.append(
                    _raised(step, "no_job_kind", f"no kind of work for {step.reason}")
                )
                continue
            repo = step.repository.rsplit("/", 1)[-1]
            pr = f"{repo}#{step.number}"
            lane_of = _reader_lane if step.owner == "reader" else _writer_lane
            lane = lane_of(repo, step.number, step.head)
            records: list[Mapping[str, Any]] = []
            for number in range(1, bounds.max_tries + 1):
                found = queue.row(_try_key(lane, number))
                if found is None:
                    break
                records.append(found)
            # A try still leased was never sent: its lease is taken again once it lapses.
            attempt = len(records) + 1
            if records and records[-1].get("state") == "leased":
                attempt = len(records)
            elif records or lane in documents:
                last = records[-1] if records else {}
                ended = _ended_without_result(last, now, ended_after)
                if lane in documents or not ended:
                    if ended:
                        raised.append(
                            _raised(step, "ended_without_result", f"{lane} is closed")
                        )
                    else:
                        left("already_sent")
                    continue
                if last.get("state") == "refused" or len(records) == bounds.max_tries:
                    raised.append(
                        _raised(
                            step,
                            "ended_without_result",
                            f"{lane} is closed after {len(records)} tries",
                        )
                    )
                    continue
            if pr in waiting:
                left("change_already_queued")
                continue
            if (
                request.max_jobs_alive is not None
                and len(alive) + len(sent) >= request.max_jobs_alive
            ):
                left("alive_limit")
                continue
            if len(sent) >= request.max_lines_per_pass:
                left("pass_limit")
                continue
            if kind.task_type not in refused_routes:
                refused_routes[kind.task_type] = _route_refusal(
                    self._read_route, kind.task_type
                )
            if refusal := refused_routes[kind.task_type]:
                raised.append(_raised(step, *refusal))
                continue
            backend_id = ""
            if attempt == bounds.max_tries:
                backend_id = request.last_try_backend_id
                if not backend_id:
                    raised.append(
                        _raised(step, "no_last_try_route", "the record names none")
                    )
                    continue
                if refusal := _pin_refusal(
                    self._read_backend, backend_id, kind.task_type
                ):
                    raised.append(_raised(step, *refusal))
                    continue
            proven = read_criteria(pr, step.ticket, step.head)
            if not proven.labels:
                raised.append(
                    _raised(step, "no_delivered_criterion", proven.unread or pr)
                )
                continue
            job = _delegation_request(
                step,
                kind,
                job=lane,
                pr=pr,
                ticket=step.ticket,
                head=step.head,
                read_at=request.made_at.astimezone(UTC).strftime(_STAMP),
                proven=proven,
                attempt=attempt,
                backend_id=backend_id,
            )
            key = _try_key(lane, attempt)
            if not queue.lease(key, _NODE):
                left("already_sent")
                continue
            queue.complete(key, _NODE, f"delegated {job.correlation_id}")
            requests.append(job)
            waiting.add(pr)
            sent.append(
                ModelWorkDriveSentJob(
                    lane=lane,
                    repository=step.repository,
                    number=step.number,
                    head=step.head,
                    reason=step.reason,
                    ticket=step.ticket,
                    obligation_id=step.obligation_id,
                    task_type=job.task_type,
                    correlation_id=job.correlation_id,
                    attempt=attempt,
                    backend_id=backend_id,
                )
            )
        result = answer(sent=tuple(sent), skipped=skipped)
        # The run's answer is the terminal event, so it is published after the requests.
        return (*requests, result) if requests else result

    async def handle_async(
        self, request: ModelWorkDriveSteps
    ) -> (
        ModelWorkDriveQueued
        | tuple[ModelWorkDriveQueued | ModelDelegateSkillRequest, ...]
    ):
        """handle blocks on the queue store, so the runtime's loop runs it on a worker thread."""
        return await asyncio.to_thread(self.handle, request)


__all__: list[str] = ["HandlerWorkDriveQueue"]
