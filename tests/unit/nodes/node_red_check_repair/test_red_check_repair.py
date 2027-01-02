# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Frozen behaviour of the named red required check workflow (OMN-28946 AC1)."""

from __future__ import annotations

from uuid import UUID

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.model_delegated_code_edit import ModelDelegatedCodeEditRequest
from omnimarket.models.red_check_repair.model_red_check_observation import (
    ModelRedCheckObservation as Seen,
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
from omnimarket.nodes.node_red_check_repair_orchestrator import (
    HandlerRedCheckRepairOrchestrator,
)
from omnimarket.nodes.node_red_check_repair_reducer import (
    HandlerRedCheckRepairReducer,
)

RUN = ModelRedCheckRepairRequest(
    run_id=UUID("11111111-1111-1111-1111-111111111111"),
    ticket="OMN-28946",
    caller_lane="lane",
    check_name="tests",
    worktree="/w",
    branch="omn-1-x",
    test_argv=("pytest", "tests/test_x.py"),
    lab_backend_id="lab-rung",
    sonnet_backend_id="sonnet-rung",
    state_root="/s",
)


class FakeSteps:
    """Answers each step from a script and keeps what was sent."""

    def __init__(
        self,
        tests_pass_on_try: int | None = 1,
        red: bool = True,
        files: bool = True,
        route_missing: str = "",
        reading_ok: bool = True,
        raise_on: str = "",
    ) -> None:
        self.tests_pass_on_try = tests_pass_on_try
        self.red = red
        self.files = files
        self.route_missing = route_missing
        self.reading_ok = reading_ok
        self.raise_on = raise_on
        self.edits: list[tuple[ModelDelegatedCodeEditRequest, str]] = []
        self.readings: list[ModelDelegateSkillRequest] = []
        self.recorded: list[ModelRedCheckState] = []
        self.steps: list[str] = []

    def handle(self, command: ModelRedCheckStepCommand) -> Seen:
        run, state = command.run, command.state
        if command.step == "read_failure":
            return self.read_failure(run)
        if command.step == "pick_files":
            return self.pick_files(run, state)
        if command.step == "send_code_edit":
            assert command.code_edit is not None
            return self.send_code_edit(command.code_edit, state.next_backend_id)
        if command.step == "run_test":
            return self.run_test(run)
        if command.step == "push_draft":
            return self.push_draft(run, state)
        if command.step == "send_reading":
            assert command.reading is not None
            return self.send_reading(command.reading, state)
        return self.record(run, state)

    def _step(self, name: str) -> None:
        self.steps.append(name)
        if name == self.raise_on:
            raise OSError("boom")

    def read_failure(self, run: ModelRedCheckRepairRequest) -> Seen:
        self._step("read_failure")
        if not self.red:
            return Seen(kind="failure_absent")
        return Seen(kind="failure_read", detail="assert 1 == 2 in src/pkg/x.py")

    def pick_files(
        self, run: ModelRedCheckRepairRequest, state: ModelRedCheckState
    ) -> Seen:
        self._step("pick_files")
        if not self.files:
            return Seen(kind="no_files")
        return Seen(
            kind="files_picked",
            writable=("src/pkg/x.py",),
            context=("tests/test_x.py",),
        )

    def send_code_edit(
        self, request: ModelDelegatedCodeEditRequest, backend_id: str
    ) -> Seen:
        self._step("send_code_edit")
        self.edits.append((request, backend_id))
        if backend_id == self.route_missing:
            return Seen(kind="route_missing", backend_id=backend_id, detail="no route")
        return Seen(
            kind="edit_applied",
            backend_id=backend_id,
            changed_paths=("src/pkg/x.py",),
        )

    def run_test(self, run: ModelRedCheckRepairRequest) -> Seen:
        self._step("run_test")
        if self.tests_pass_on_try == len(self.edits):
            return Seen(kind="test_passed")
        return Seen(kind="test_failed", detail=f"still red after {len(self.edits)}")

    def push_draft(
        self, run: ModelRedCheckRepairRequest, state: ModelRedCheckState
    ) -> Seen:
        self._step("push_draft")
        return Seen(kind="pushed", head_sha="abc1234")

    def send_reading(
        self, request: ModelDelegateSkillRequest, state: ModelRedCheckState
    ) -> Seen:
        self._step("send_reading")
        self.readings.append(request)
        return Seen(kind="reading_accepted" if self.reading_ok else "reading_refused")

    def record(
        self, run: ModelRedCheckRepairRequest, state: ModelRedCheckState
    ) -> Seen:
        self.recorded.append(state)
        return Seen(kind="recorded")


def run(steps: FakeSteps) -> ModelRedCheckState:
    handler = HandlerRedCheckRepairOrchestrator()
    handler.steps = steps
    return handler.handle(RUN)


def test_first_lab_try_passes_and_is_pushed_read_and_recorded() -> None:
    steps = FakeSteps()
    state = run(steps)
    assert (state.state, state.terminal, state.outcome) == (
        "recorded",
        True,
        "repaired",
    )
    assert steps.steps == [
        "read_failure",
        "pick_files",
        "send_code_edit",
        "run_test",
        "push_draft",
        "send_reading",
    ]
    assert [b for _, b in steps.edits] == ["lab-rung"]
    assert len(steps.readings) == 1
    assert steps.readings[0].task_type == "code_review"
    assert [s.outcome for s in steps.recorded] == ["repaired"]
    assert state.head_sha == "abc1234"


def test_two_failed_lab_tries_then_sonnet_and_never_a_third_lab_try() -> None:
    steps = FakeSteps(tests_pass_on_try=3)
    state = run(steps)
    assert [b for _, b in steps.edits] == ["lab-rung", "lab-rung", "sonnet-rung"]
    assert state.outcome == "repaired"
    assert state.backends_used == ("lab-rung", "lab-rung", "sonnet-rung")


def test_each_try_is_one_delegation_request_with_its_own_id_and_the_failure() -> None:
    steps = FakeSteps(tests_pass_on_try=3)
    run(steps)
    requests = [r for r, _ in steps.edits]
    assert len({r.correlation_id for r in requests}) == 3
    assert "assert 1 == 2" in requests[0].task
    assert "still red after 2" in requests[2].task
    assert requests[0].writable_globs == ("src/pkg/x.py",)
    assert requests[0].ticket == "OMN-28946"
    assert requests[0].checks[0].argv == ("pytest", "tests/test_x.py")


def test_all_three_tries_red_records_exhausted_and_pushes_nothing() -> None:
    steps = FakeSteps(tests_pass_on_try=None)
    state = run(steps)
    assert state.outcome == "tries_exhausted"
    assert state.tries == 3
    assert "push_draft" not in steps.steps
    assert [s.outcome for s in steps.recorded] == ["tries_exhausted"]


@pytest.mark.parametrize(
    ("steps", "outcome"),
    [
        (FakeSteps(red=False), "not_red"),
        (FakeSteps(files=False), "no_files"),
        (FakeSteps(route_missing="lab-rung"), "route_missing"),
        (FakeSteps(reading_ok=False), "reading_refused"),
        (FakeSteps(raise_on="run_test"), "step_failed"),
    ],
)
def test_every_stop_is_recorded_with_its_name(steps: FakeSteps, outcome: str) -> None:
    state = run(steps)
    assert state.outcome == outcome
    assert [s.outcome for s in steps.recorded] == [outcome]


def test_a_missing_sonnet_route_is_a_named_refusal_not_another_lab_try() -> None:
    steps = FakeSteps(tests_pass_on_try=None, route_missing="sonnet-rung")
    state = run(steps)
    assert state.outcome == "route_missing"
    assert [b for _, b in steps.edits] == ["lab-rung", "lab-rung", "sonnet-rung"]


def _fold(*seen: Seen) -> ModelRedCheckState:
    return HandlerRedCheckRepairReducer().handle(
        ModelRedCheckReducerRequest(run=RUN, observations=seen)
    )


def _two_red_lab_tries() -> list[Seen]:
    tried = [
        Seen(kind="edit_applied", backend_id="lab-rung"),
        Seen(kind="test_failed"),
    ]
    return [
        Seen(kind="failure_read", detail="red"),
        Seen(kind="files_picked", writable=("src/a.py",)),
        *tried,
        *tried,
    ]


def test_the_reducer_names_sonnet_after_two_failed_tries() -> None:
    state = _fold(*_two_red_lab_tries())
    assert (state.state, state.next_backend_id) == ("editing", "sonnet-rung")


def test_the_reducer_refuses_a_third_lab_try() -> None:
    with pytest.raises(ValueError, match="sonnet-rung"):
        _fold(*_two_red_lab_tries(), Seen(kind="edit_applied", backend_id="lab-rung"))


def test_the_reducer_refuses_a_step_out_of_order() -> None:
    with pytest.raises(ValueError, match="unexpected"):
        _fold(Seen(kind="pushed"))


_REPAIRED_RUN = (
    Seen(kind="failure_read", detail="red"),
    Seen(kind="files_picked", writable=("src/a.py",)),
    Seen(kind="edit_applied", backend_id="lab-rung"),
    Seen(kind="test_passed"),
    Seen(kind="pushed", head_sha="abc1234"),
    Seen(kind="reading_accepted"),
    Seen(kind="recorded"),
)


@pytest.mark.parametrize(
    ("steps_seen", "state"),
    [
        (0, "reading_failure"),
        (1, "picking_files"),
        (2, "editing"),
        (3, "testing"),
        (4, "pushing"),
        (5, "second_reading"),
        (6, "recording"),
        (7, "recorded"),
    ],
)
def test_the_reducer_holds_each_contract_state(steps_seen: int, state: str) -> None:
    assert _fold(*_REPAIRED_RUN[:steps_seen]).state == state
