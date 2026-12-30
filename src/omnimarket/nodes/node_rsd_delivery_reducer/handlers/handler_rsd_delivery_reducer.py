# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure, ordered fold of one change from its checks to the first real use (OMN-26706).

The contract's ``state_machine`` is the only table of states and edges. The reducer
holds the evidence guards. It reads no file of its own (the packaged contract comes from the
existing reader) and reads no clock: the caller supplies the observations. It has no repair limit of its own: the
repeat rule and the help budget belong to the lane work reducer.
"""

from __future__ import annotations

from omnibase_core.models.contracts.subcontracts.model_fsm_subcontract import (
    ModelFSMSubcontract,
)

from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_request import (
    ModelAdoption,
    ModelHandoff,
    ModelMerged,
    ModelRed,
    ModelReplacement,
    ModelRsdDeliveryReducerRequest,
    Observation,
)
from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_result import (
    ModelRsdDeliveryReducerResult,
    ModelStep,
)
from omnimarket.work_ledger_bus.bus import node_contract


def load_delivery_machine() -> ModelFSMSubcontract:
    """This node's packaged ``state_machine`` block as a subcontract."""
    return ModelFSMSubcontract.model_validate(
        node_contract("node_rsd_delivery_reducer")["state_machine"]
    )


def reduce_delivery(
    request: ModelRsdDeliveryReducerRequest,
) -> ModelRsdDeliveryReducerResult:
    """Fold the caller's observations over the contract's edges."""
    machine = load_delivery_machine()
    edges = {(t.from_state, t.trigger): t.to_state for t in machine.transitions}
    events = order_observations(request)
    reader = request.independent_reader.casefold()
    state = machine.initial_state
    head = request.head_sha
    heads = {head}
    merge: str | None = None
    worker: str | None = None
    adoption: ModelAdoption | None = None
    job: str | None = None
    failure: str | None = None
    repairs = 0
    path: list[ModelStep] = []
    for event in events:
        if event.head_sha != head:
            raise ValueError("observation is for another revision")
        if (state, event.kind) not in edges:
            raise ValueError("unexpected event for current state")
        if event.kind in ("head_replaced", "adopted") and (
            event.actor.casefold() == reader
        ):
            raise ValueError("independent reader cannot author or adopt a revision")
        if (
            isinstance(event, (ModelAdoption, ModelHandoff))
            and event.merge_sha != merge
        ):
            raise ValueError("worker evidence is for another merge")
        if isinstance(event, ModelReplacement):
            if event.new_head in heads:
                raise ValueError("replacement needs a fresh revision")
            if failure is not None:
                repairs += 1
            failure = None
            head = event.new_head
            heads.add(head)
        elif isinstance(event, ModelRed):
            failure = event.failed_check
        elif event.kind in ("check_pending", "check_green"):
            failure = None
        elif isinstance(event, ModelMerged):
            merge = event.merge_sha
        elif isinstance(event, ModelAdoption):
            if worker is not None and event.worker != worker:
                raise ValueError("rollout evidence is for a different worker")
            adoption = event if event.kind == "adopted" else None
            worker = event.worker if adoption else None
        elif isinstance(event, ModelHandoff):
            if (
                adoption is None
                or not adoption.observed_at < event.started_at <= event.observed_at
            ):
                raise ValueError(
                    "job must start after the latest adoption and before its receipt"
                )
            check_handoff(event, request, worker)
            job = event.job_id
        after = edges[state, event.kind]
        path.append(
            ModelStep(
                event_id=event.event_id,
                before=state,
                trigger=event.kind,
                after=after,
                source=event.source,
            )
        )
        state = after
    return ModelRsdDeliveryReducerResult(
        correlation_id=request.correlation_id,
        ticket=request.ticket,
        evidence_mode=request.evidence_mode,
        repo=request.repo,
        pr=request.pr,
        head_sha=head,
        merge_sha=merge,
        worker=worker,
        job_id=job,
        repairs=repairs,
        failed_check=failure,
        state=state,
        terminal=state in machine.terminal_states,
        accepts=tuple(name for origin, name in edges if origin == state),
        path=tuple(path),
        observed_at=events[-1].observed_at if events else None,
        reason=events[-1].reason if events else "Awaiting current evidence.",
    )


def order_observations(
    request: ModelRsdDeliveryReducerRequest,
) -> tuple[Observation, ...]:
    """Return the request's events in order, each once, refusing foreign, conflicting or broken chains."""
    expected_subject = f"{request.repo}#{request.pr}/{request.ticket}"
    kept: list[Observation] = []
    kept_by_id: dict[str, Observation] = {}
    for event in request.events:
        if (
            event.correlation_id != request.correlation_id
            or event.subject != expected_subject
        ):
            raise ValueError("event belongs to another repair")
        if event.event_id in kept_by_id:
            if kept_by_id[event.event_id] != event:
                raise ValueError("conflicting event replay")
            continue
        if kept:
            last = kept[-1]
            if event.parent != last.event_id or event.observed_at < last.observed_at:
                raise ValueError("event gap or out-of-order observation")
        else:
            if event.parent is not None:
                raise ValueError("event gap or out-of-order observation")
        kept.append(event)
        kept_by_id[event.event_id] = event
    return tuple(kept)


def check_handoff(
    event: ModelHandoff, request: ModelRsdDeliveryReducerRequest, worker: str | None
) -> None:
    """Refuse a handoff report that is not independent evidence on the adopted worker."""
    if (
        event.actor != request.independent_reader
        or event.worker != worker
        or not event.real_job
    ):
        raise ValueError("require independent evidence on the adopted worker")
    if event.command != event.declared_command:
        raise ValueError("job command differs from the independent contract")
    if not event.command[
        : len(request.command_prefix)
    ] == request.command_prefix or len(event.command) <= len(request.command_prefix):
        raise ValueError("job did not exercise the required command")
    passed = event.verdict == "READY" and event.control_failed
    if (event.kind == "handoff_verified") != passed:
        raise ValueError("handoff outcome disagrees with evidence")
    return


class HandlerRsdDeliveryReducer:
    """The contract owns every allowed edge. The reducer guards its evidence."""

    def handle(
        self, request: ModelRsdDeliveryReducerRequest
    ) -> ModelRsdDeliveryReducerResult:
        return reduce_delivery(request)


__all__ = ["HandlerRsdDeliveryReducer", "load_delivery_machine", "reduce_delivery"]
