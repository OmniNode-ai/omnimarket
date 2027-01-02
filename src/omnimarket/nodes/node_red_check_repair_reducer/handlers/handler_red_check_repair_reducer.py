# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fold red-check-repair observations over the contract state machine."""

from __future__ import annotations

from omnimarket.models.red_check_repair.model_red_check_reducer import (
    ModelRedCheckReducerRequest,
    ModelRedCheckState,
    RedCheckOutcome,
)
from omnimarket.models.red_check_repair.model_red_check_repair_request import (
    ModelRedCheckRepairRequest,
)
from omnimarket.work_ledger_bus.bus import node_contract

_TRY_KINDS = frozenset({"edit_applied", "edit_failed", "route_missing"})
_OUTCOMES: dict[str, RedCheckOutcome] = {
    "failure_absent": "not_red",
    "no_files": "no_files",
    "route_missing": "route_missing",
    "edit_failed_last": "tries_exhausted",
    "test_failed_last": "tries_exhausted",
    "push_failed": "push_failed",
    "reading_accepted": "repaired",
    "reading_refused": "reading_refused",
    "step_failed": "step_failed",
}


class HandlerRedCheckRepairReducer:
    """Pure fold of observations over the contract state machine."""

    def _backend_for(
        self, run: ModelRedCheckRepairRequest, try_number: int, lab_tries: int
    ) -> str:
        if try_number <= lab_tries:
            return run.lab_backend_id
        return run.sonnet_backend_id

    def handle(self, request: ModelRedCheckReducerRequest) -> ModelRedCheckState:
        run = request.run
        contract = node_contract("node_red_check_repair_reducer")
        lab_tries = int(contract["try_policy"]["lab_tries"])
        total = lab_tries + int(contract["try_policy"]["sonnet_tries"])
        machine = contract["state_machine"]
        terminal_states = frozenset(machine["terminal_states"])
        edges = {
            (t["from_state"], t["trigger"]): t["to_state"]
            for t in machine["transitions"]
        }
        state = str(machine["initial_state"])
        tries = 0
        outcome: RedCheckOutcome | None = None
        failure = ""
        writable: tuple[str, ...] = ()
        context: tuple[str, ...] = ()
        changed: set[str] = set()
        head_sha = ""
        backends_used: list[str] = []
        detail = ""
        for observation in request.observations:
            kind = observation.kind
            trigger: str = kind
            if kind in _TRY_KINDS:
                tries += 1
                expected = self._backend_for(run, tries, lab_tries)
                if observation.backend_id != expected:
                    raise ValueError(
                        f"try {tries} used backend {observation.backend_id!r}, "
                        f"expected backend {expected}"
                    )
                backends_used.append(observation.backend_id)
                if kind == "edit_failed" and tries == total:
                    trigger = "edit_failed_last"
            elif kind == "test_failed" and tries == total:
                trigger = "test_failed_last"
            next_state = edges.get((state, trigger))
            if next_state is None:
                raise ValueError(f"unexpected step {trigger} for state {state}")
            entering_recording = next_state == "recording" and state != "recording"
            state = next_state
            if kind in {"failure_read", "test_failed", "edit_failed"}:
                failure = observation.detail
            if kind == "files_picked":
                writable = tuple(observation.writable)
                context = tuple(observation.context)
            if kind in _TRY_KINDS:
                changed.update(observation.changed_paths)
            if kind == "pushed":
                head_sha = observation.head_sha
            if kind != "recorded":
                detail = observation.detail
            if entering_recording:
                outcome = _OUTCOMES.get(trigger)
        next_backend = ""
        if tries < total:
            next_backend = self._backend_for(run, tries + 1, lab_tries)
        return ModelRedCheckState(
            state=state,
            terminal=state in terminal_states,
            outcome=outcome,
            tries=tries,
            next_backend_id=next_backend,
            failure=failure,
            writable=writable,
            context=context,
            changed_paths=tuple(sorted(changed)),
            head_sha=head_sha,
            backends_used=tuple(backends_used),
            detail=detail,
        )


__all__ = ["HandlerRedCheckRepairReducer"]
