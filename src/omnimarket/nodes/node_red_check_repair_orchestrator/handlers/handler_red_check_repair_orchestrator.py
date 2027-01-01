# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one named red required check repair: fold, send the one named step, repeat."""

from __future__ import annotations

from typing import Any
from uuid import uuid5

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.model_delegated_code_edit import (
    ModelDeclaredCheck,
    ModelDelegatedCodeEditRequest,
)
from omnimarket.models.red_check_repair.model_red_check_observation import (
    ModelRedCheckObservation,
)
from omnimarket.models.red_check_repair.model_red_check_reducer import (
    ModelRedCheckReducerRequest,
    ModelRedCheckState,
)
from omnimarket.models.red_check_repair.model_red_check_repair_request import (
    ModelRedCheckRepairRequest,
)
from omnimarket.models.red_check_repair.model_red_check_step_command import (
    ModelRedCheckStepCommand,
)
from omnimarket.nodes.node_red_check_repair_orchestrator.protocols.protocol_red_check_step import (
    ProtocolRedCheckStep,
)
from omnimarket.nodes.node_red_check_repair_reducer import (
    HandlerRedCheckRepairReducer,
)
from omnimarket.work_ledger_bus.bus import node_contract

RED_CHECK_STEP_SERVICE: type[Any] = ProtocolRedCheckStep


class HandlerRedCheckRepairOrchestrator:
    """The reducer holds the state; this only sends the step the contract names for it."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelRedCheckRepairRequest) -> ModelRedCheckState:
        steps: ProtocolRedCheckStep = self._container.get_service(
            RED_CHECK_STEP_SERVICE
        )
        contract = node_contract("node_red_check_repair_orchestrator")
        reducer = HandlerRedCheckRepairReducer()
        seen: list[ModelRedCheckObservation] = []
        bound = contract["edit_policy"]["step_bound"]
        for _ in range(bound):
            state = reducer.handle(
                ModelRedCheckReducerRequest(run=request, observations=tuple(seen))
            )
            if state.terminal:
                return state
            step = contract["next_actions"][state.state]["step"]
            try:
                command = self._command(step, request, state, contract)
                seen.append(steps.handle(command))
            except Exception as exc:
                if step == "record":
                    raise
                seen.append(
                    ModelRedCheckObservation(
                        kind="step_failed", detail=f"{type(exc).__name__}: {exc}"
                    )
                )
        raise RuntimeError(f"red check repair exceeded {bound} steps")

    def _command(
        self,
        step: str,
        run: ModelRedCheckRepairRequest,
        state: ModelRedCheckState,
        contract: dict[str, Any],
    ) -> ModelRedCheckStepCommand:
        code_edit = None
        reading = None
        if step == "send_code_edit":
            policy = contract["edit_policy"]
            task = (
                f"Repair the red required check {run.check_name!r}. "
                f"Test command: {' '.join(run.test_argv)}. "
                f"Last failure: {state.failure}. "
                "Make the smallest source repair that makes the check pass."
            )
            code_edit = ModelDelegatedCodeEditRequest(
                correlation_id=str(uuid5(run.run_id, f"edit-{state.tries + 1}")),
                task=task[: policy["task_chars"]],
                workspace_root=run.worktree,
                writable_globs=state.writable,
                context_paths=state.context,
                checks=(ModelDeclaredCheck(name="named-test", argv=run.test_argv),),
                max_turns=policy["turns"],
                ticket=run.ticket,
                caller_lane=run.caller_lane,
            )
        if step == "send_reading":
            reading = ModelDelegateSkillRequest(
                prompt=(
                    f"Review the repair of the red required check {run.check_name!r}. "
                    f"Changed paths: {', '.join(state.changed_paths)}. "
                    f"Head SHA: {state.head_sha}. "
                    "The commit is appended by the sender. "
                    "The first line of your reply must be ACCEPT or REFUSE."
                ),
                task_type="code_review",
                source="claude-code",
                correlation_id=uuid5(run.run_id, "reading"),
                working_directory=run.worktree,
            )
        return ModelRedCheckStepCommand.model_validate(
            {
                "step": step,
                "run": run,
                "state": state,
                "code_edit": code_edit,
                "reading": reading,
            }
        )


__all__ = ["RED_CHECK_STEP_SERVICE", "HandlerRedCheckRepairOrchestrator"]
