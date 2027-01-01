# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the declared reduction step and propose exactly one owned action (OMN-26706).

It selects proposals only: no transport, no executor, no credential, no clock and no
dispatch. The next actions and the work policy are declared in the contract.
"""

from __future__ import annotations

import json
from hashlib import sha256

from omnibase_core.models.contracts.model_workflow_config import ModelWorkflowConfig

from omnimarket.models.rsd_delivery.model_rsd_delivery_orchestrator_request import (
    ModelRsdDeliveryOrchestratorRequest,
)
from omnimarket.models.rsd_delivery.model_rsd_delivery_orchestrator_result import (
    ModelDeliveryAction,
    ModelRsdDeliveryOrchestratorResult,
)
from omnimarket.models.rsd_delivery.model_rsd_delivery_plan import (
    ModelRsdDeliveryPlan,
    ModelStepBinding,
    ModelWorkPolicy,
)
from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_result import (
    ModelRsdDeliveryReducerResult,
)
from omnimarket.models.rsd_delivery.model_work_window import (
    ModelAssignment,
    ModelWorkDecision,
    ModelWorkWindow,
)
from omnimarket.nodes.node_rsd_delivery_reducer import (
    load_delivery_machine,
    reduce_delivery,
)
from omnimarket.work_ledger_bus.bus import node_contract


def load_delivery_plan() -> ModelRsdDeliveryPlan:
    """This node's packaged one-step graph, next actions and work policy."""
    document = node_contract("node_rsd_delivery_orchestrator")
    raw = document["workflow_coordination"]
    definition = ModelWorkflowConfig.model_validate(raw).workflow_definition
    if definition is None or definition.execution_graph is None:
        raise ValueError("missing graph")
    (step,) = definition.execution_graph.nodes
    if step.node_type != "REDUCER_GENERIC" or step.depends_on:
        raise ValueError("one root reducer is required")
    graph = raw["workflow_definition"]
    ModelStepBinding.model_validate(
        graph["execution_graph"]["nodes"][0].get("step_config")
    )
    return ModelRsdDeliveryPlan.model_validate(
        {
            "next_actions": document["next_actions"],
            "work_policy": document["work_policy"],
            "repair_policy": document["repair_policy"],
        }
    )


def check_plan(plan: ModelRsdDeliveryPlan) -> None:
    """Refuse a plan that does not give each open state one action and one wait."""
    machine = load_delivery_machine()
    open_states = {s.state_name for s in machine.states} - set(machine.terminal_states)
    if set(plan.next_actions) != open_states:
        raise ValueError(
            "each nonterminal needs one action and terminal states need none"
        )
    policy = plan.work_policy
    named = set(policy.observation_only + policy.requires_lab + policy.requires_job)
    if set(policy.resume_on) != open_states or not named <= open_states:
        raise ValueError("missing or unknown resume condition")
    if not policy.priority or len(set(policy.priority)) != len(policy.priority):
        raise ValueError("invalid priority order")
    owners = {action.owner for action in plan.next_actions.values()}
    policy_actions = (
        plan.repair_policy.at_limit,
        plan.repair_policy.at_unknown_history,
    )
    if any(action.owner not in owners for action in policy_actions):
        raise ValueError("the repair policy needs a known owner at the limit")


def choose_work(
    policy: ModelWorkPolicy,
    window: ModelWorkWindow,
    result: ModelRsdDeliveryReducerResult,
    action: ModelDeliveryAction | None,
    key: str | None,
) -> ModelWorkDecision:
    """One owned step, keeping the primary and its return condition."""
    if result.terminal:
        passed = result.state == "verified"
        return ModelWorkDecision(
            mode="complete" if passed else "intervene",
            ticket=result.ticket,
            step="Record the verified handoff."
            if passed
            else "Escalate the stop with its evidence. Do not retry.",
            key=f"{result.correlation_id}/{result.state}/{result.path[-1].event_id}",
        )
    if action is None or key is None:
        raise ValueError("missing action")
    state = result.state
    resume = policy.resume_on[state]
    if (
        action.owner == window.actor
        and state not in policy.observation_only
        and not (window.lab_hold and state in policy.requires_lab)
        and (state not in policy.requires_job or window.job_available)
    ):
        return ModelWorkDecision(
            mode="primary",
            ticket=result.ticket,
            step=action.description,
            key=f"{key}/{window.job_available}"
            if state in policy.requires_job
            else key,
        )
    chosen = pick_assignment(window, policy.priority, result.ticket)
    if chosen is not None:
        return ModelWorkDecision(
            mode="independent",
            ticket=chosen.ticket,
            step=chosen.step,
            resume_on=resume,
            message_id=chosen.message_id,
            key=f"assignment/{chosen.message_id}",
        )
    request_key = f"seek/{result.correlation_id}/{result.head_sha}/{window.actor}"
    if window.last_completed:
        request_key += f"/after/{window.last_completed}"
    if len(request_key.encode()) > 128:
        request_key = "seek/" + sha256(request_key.encode()).hexdigest()
    return ModelWorkDecision(
        mode="seek_assignment",
        ticket=result.ticket,
        resume_on=resume,
        step="Reconcile pending Concord work. If none is available, request one ranked independent step once.",
        key=request_key,
    )


def action_key(
    result: ModelRsdDeliveryReducerResult,
    action: ModelDeliveryAction,
    command_prefix: tuple[str, ...],
) -> str:
    """One key for one wait: repeated observations of it give the same key."""
    entry = None
    for step in result.path:
        if step.before != step.after:
            entry = step.event_id
    identity = [
        result.evidence_mode,
        str(result.correlation_id),
        result.repo,
        result.pr,
        result.ticket,
        result.head_sha,
        result.merge_sha,
        result.worker,
        result.state,
        entry,
        action.owner,
        action.command,
        result.failed_check,
        command_prefix,
    ]
    return sha256(
        json.dumps(identity, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def pick_assignment(
    window: ModelWorkWindow, priority: list[int], primary_ticket: str
) -> ModelAssignment | None:
    """The one independent assignment this actor may take, or None."""
    eligible = []
    for assignment in window.assignments:
        if assignment.owner.casefold() != window.actor.casefold():
            continue
        if assignment.message_id == window.last_completed:
            continue
        if assignment.ticket.casefold() == primary_ticket.casefold():
            continue
        if assignment.state not in ("active", "ready"):
            continue
        if window.lab_hold and assignment.needs_lab:
            continue
        if assignment.rank not in priority:
            if assignment.state == "active":
                raise ValueError(
                    f"active assignment {assignment.message_id} for "
                    f"{assignment.ticket} names rank {assignment.rank} "
                    "outside the priority list"
                )
            continue
        eligible.append(assignment)
    if not eligible:
        return None
    return min(
        eligible,
        key=lambda a: (
            0 if a.state == "active" else 1,
            priority.index(a.rank),
            str(a.message_id),
        ),
    )


class HandlerRsdDeliveryOrchestrator:
    """Select proposals only. No transport, executor, credential or clock."""

    def handle(
        self, request: ModelRsdDeliveryOrchestratorRequest
    ) -> ModelRsdDeliveryOrchestratorResult:
        plan = load_delivery_plan()
        check_plan(plan)
        owners = {
            **request.owners,
            "independent_reader": request.delivery.independent_reader,
        }
        if {action.owner for action in plan.next_actions.values()} != owners.keys():
            raise ValueError("missing or unexpected role assignments")
        result = reduce_delivery(request.delivery)
        action = None
        key = None
        reason = result.reason
        if not result.terminal:
            template = plan.next_actions[result.state]
            if result.state == "repair_needed":
                if result.repairs is None:
                    template = plan.repair_policy.at_unknown_history
                    reason = plan.repair_policy.unknown_history_reason
                elif result.repairs >= request.delivery.repair_limit:
                    template = plan.repair_policy.at_limit
            action = template.model_copy(update={"owner": owners[template.owner]})
            key = action_key(result, action, request.delivery.command_prefix)
        return ModelRsdDeliveryOrchestratorResult(
            **{**result.model_dump(), "reason": reason},
            next_action=action,
            action_key=key,
            work_decision=choose_work(
                plan.work_policy, request.work, result, action, key
            )
            if request.work
            else None,
        )


__all__ = ["HandlerRsdDeliveryOrchestrator"]
