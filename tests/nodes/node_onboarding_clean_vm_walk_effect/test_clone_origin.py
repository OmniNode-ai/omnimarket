# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the walk may say and delete when its clone command does not succeed."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence

import pytest

from omnimarket.nodes.node_onboarding_clean_vm_walk_effect.handlers.handler_onboarding_clean_vm_walk import (
    HandlerOnboardingCleanVmWalk,
)
from omnimarket.nodes.node_onboarding_clean_vm_walk_effect.models.model_clean_vm_walk import (
    EnumWalkOutcome,
    ModelRunnerResult,
    ModelWalkReceipt,
)
from tests.nodes.node_onboarding_clean_vm_walk.test_clean_vm_walk import request

pytestmark = pytest.mark.unit

VM = "onex-walk-1234abcd"
# An ordinary refusal, a transport timeout, a signal or SSH loss, and no reply at all.
ANSWERS: tuple[int | None, ...] = (1, 2, 124, 137, 255, None)


class MachineHost:
    """A scripted host that keeps its own list of machines."""

    def __init__(
        self,
        machines: set[str],
        *,
        clone_answer: int | None,
        clone_creates: bool,
        list_exit: int = 0,
    ) -> None:
        self.machines = set(machines)
        self.clone_answer = clone_answer
        self.clone_creates = clone_creates
        self.list_exit = list_exit
        self.verbs: list[str] = []
        self.list_argv: list[str] = []

    def run(self, argv: Sequence[str], *, timeout_seconds: float) -> ModelRunnerResult:
        verb = argv[1]
        stdout = ""
        exit_code = 0
        if verb != "--version":
            self.verbs.append(verb)
        if verb == "list":
            self.list_argv = list(argv[1:])
            exit_code = self.list_exit
            stdout = "".join(f"{name}\n" for name in sorted(self.machines))
        elif verb == "clone":
            if self.clone_creates:
                self.machines.add(argv[3])
            if self.clone_answer is None:
                raise subprocess.TimeoutExpired(cmd="tart clone", timeout=1)
            exit_code = self.clone_answer
        elif verb == "delete":
            self.machines.discard(argv[2])
        elif verb != "--version":
            # Nothing past the clone is under test here.
            exit_code = 1
        return ModelRunnerResult(exit_code=exit_code, stdout=stdout, stderr="")

    def start(self, argv: Sequence[str]) -> None:
        self.verbs.append(argv[1])


def _walk(host: MachineHost) -> ModelWalkReceipt:
    return HandlerOnboardingCleanVmWalk(runner=host).handle(request())


@pytest.mark.parametrize("creates", [True, False])
@pytest.mark.parametrize("answer", ANSWERS)
def test_clone_exit_origin_unknown(answer: int | None, creates: bool) -> None:
    host = MachineHost({"someone-else"}, clone_answer=answer, clone_creates=creates)

    receipt = _walk(host)
    failure = receipt.failure_text or ""

    assert receipt.outcome == EnumWalkOutcome.FAILED
    assert f"It is not known who created VM {VM}" in failure
    reply = "gave no reply" if answer is None else f"exit {answer}"
    assert f"ended without success ({reply})" in failure
    assert "was not created by this walk" not in failure
    assert receipt.vm_deleted is False
    assert receipt.vm_spec.vm_name == VM
    assert "stop" not in host.verbs
    assert "delete" not in host.verbs


@pytest.mark.parametrize("answer", [0, *ANSWERS])
def test_preexisting_machine_is_kept(answer: int | None) -> None:
    host = MachineHost({VM}, clone_answer=answer, clone_creates=False)

    receipt = _walk(host)
    failure = receipt.failure_text or ""

    # The list is the only command: no clone is sent over a listed name.
    assert host.verbs == ["list"]
    assert VM in host.machines
    assert receipt.outcome == EnumWalkOutcome.FAILED
    assert receipt.vm_deleted is False
    assert f"VM {VM} is already listed, so no clone was sent" in failure
    assert f"VM {VM} was not created by this walk" in failure
    assert "It is not known" not in failure


def test_an_unreadable_machine_list_clones_nothing() -> None:
    host = MachineHost(set(), clone_answer=0, clone_creates=True, list_exit=255)

    receipt = _walk(host)

    assert receipt.outcome == EnumWalkOutcome.FAILED
    assert host.verbs == ["list"]
    assert receipt.vm_deleted is False
    assert "It is not known" not in (receipt.failure_text or "")


def test_only_the_exact_name_counts_as_already_there() -> None:
    host = MachineHost({f"{VM}-old"}, clone_answer=1, clone_creates=False)

    failure = _walk(host).failure_text or ""

    assert f"It is not known who created VM {VM}" in failure
    assert "was not created by this walk" not in failure


def test_the_machine_list_reads_local_names_only() -> None:
    host = MachineHost(set(), clone_answer=1, clone_creates=False)

    _walk(host)

    assert host.list_argv == ["list", "--source", "local", "--quiet"]
