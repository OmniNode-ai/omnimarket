# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed or rolled-back lab roll writes a STATUS row that names the failing step and its cause (OMN-27589, AC5).

Built from the two rows a roll wrote without a cause: a refused apply that named only the exception class, and a failed
check whose detail was empty. Also: the sign-in check waits for the seed Job of the apply before it submits the smoke.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelWorkloadImage
from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_check,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutCommandError,
    LabRolloutContext,
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelRolloutCheck,
)
from tests.nodes.node_lab_rollout_scheduled_effect.test_golden_chain_lab_rollout_scheduled import (
    SETTINGS,
    T0,
    Rig,
    make_ports,
    tick,
)

pytestmark = pytest.mark.unit

NEWER = "20261219T121025Z-f98a6b54"
OLDER = "20261214T1906Z-0f0f0f0f"
NEWER2 = "20261219T123004Z-8abed81e"


def _rig(
    *,
    apply_raises: Exception | None = None,
    signin_ok: bool = True,
    answer_ok: bool = True,
    check_detail: str = "",
) -> Rig:
    return make_ports(
        tags=(NEWER, OLDER),
        images=(ModelWorkloadImage(image="runtime", tag=OLDER),),
        apply_raises=apply_raises,
        signin_ok=signin_ok,
        answer_ok=answer_ok,
        check_detail=check_detail,
    )


def test_refused_apply_row_carries_the_first_line_of_the_command_message() -> None:
    rig = _rig(
        apply_raises=LabRolloutCommandError(
            "kubectl exited 1: error: the Job is invalid\nsecond line never in the row"
        )
    )
    event = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS).handle(
        tick(T0)
    )
    assert event is not None
    detail = rig.status.rows[0].detail
    assert detail.startswith(
        "the roll was refused at step apply: LabRolloutCommandError"
    )
    assert "kubectl exited 1: error: the Job is invalid" in detail
    assert "second line" not in detail


def test_bare_command_error_still_names_the_step() -> None:
    rig = _rig(apply_raises=LabRolloutCommandError("kubectl exited 1"))
    HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS).handle(tick(T0))
    assert "step apply" in rig.status.rows[0].detail
    assert "kubectl exited 1" in rig.status.rows[0].detail


def test_failed_check_without_detail_names_the_failing_steps() -> None:
    rig = _rig(signin_ok=False, answer_ok=False, check_detail="")
    HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS).handle(tick(T0))
    row = rig.status.rows[0]
    assert row.verdict.value == "rolled_back"
    assert "signin_ok=False answer_ok=False" in row.detail
    assert "failing step: sign-in, answer" in row.detail
    assert "the check gave no detail" in row.detail


def test_failed_check_row_carries_the_check_detail() -> None:
    rig = _rig(signin_ok=False, answer_ok=True, check_detail="onex-api not rolled out")
    HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS).handle(tick(T0))
    detail = rig.status.rows[0].detail
    assert "failing step: sign-in" in detail
    assert "onex-api not rolled out" in detail


def test_check_that_could_not_run_carries_the_message_first_line() -> None:
    rig = _rig()

    class Boom:
        def check(self, namespace: str) -> ModelRolloutCheck:
            raise LabRolloutCommandError("kubectl exited 7: no route\nmore")

    ports = rig.ports.__class__(
        registry=rig.ports.registry,
        workloads=rig.ports.workloads,
        applier=rig.ports.applier,
        check=Boom(),
        status=rig.ports.status,
    )
    HandlerLabRolloutScheduled(ports=ports, settings=SETTINGS).handle(tick(T0))
    detail = rig.status.rows[0].detail
    assert "step check" in detail
    assert "kubectl exited 7: no route" in detail
    assert "more" not in detail.split("no route", 1)[1].split(";")[0]


def test_command_error_message_carries_stderr_first_line() -> None:
    class Runner:
        def run(
            self,
            argv: tuple[str, ...],
            *,
            env: Mapping[str, str],
            stdin: str | None = None,
        ) -> ModelCommandResult:
            return ModelCommandResult(
                returncode=2, stderr="Error from server: forbidden\ntrace line"
            )

    class Reader:
        def read(self, key_name: str) -> str | None:
            return "x"

    ctx = LabRolloutContext(Reader(), {}, Runner())
    with pytest.raises(LabRolloutCommandError) as err:
        ctx.run(("/usr/bin/kubectl", "get"))
    assert str(err.value) == "kubectl exited 2: Error from server: forbidden"


SMOKE_OK = """== delegation_events row for correlation 1f2e3d4c-0000-4000-8000-000000000001 ==
1f2e3d4c-0000-4000-8000-000000000001|tenant|uuid|2026-12-17|local|qwen|t|0.01
"""


def _recording(
    *, seed_listing: str, seed_wait_code: int = 0
) -> tuple[list[tuple[str, ...]], runtime_lab_rollout_check.Run]:
    calls: list[tuple[str, ...]] = []

    def run(
        argv: Sequence[str], env: dict[str, str] | None
    ) -> subprocess.CompletedProcess[str]:
        calls.append(tuple(argv))
        if argv[0] == "bash":
            return subprocess.CompletedProcess(list(argv), 0, SMOKE_OK, "")
        if "get" in argv and "jobs" in argv:
            return subprocess.CompletedProcess(list(argv), 0, seed_listing, "")
        if "wait" in argv:
            return subprocess.CompletedProcess(list(argv), seed_wait_code, "", "")
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    return calls, run


def test_signin_check_waits_for_the_newest_seed_job_before_the_smoke() -> None:
    calls, run = _recording(
        seed_listing="job.batch/onex-seed-old\njob.batch/migrate-1\njob.batch/onex-seed-new\n"
    )
    result = runtime_lab_rollout_check.check("ns", Path("smoke.sh"), "300s", run)
    assert result.signin_ok
    assert result.answer_ok
    waits = [c for c in calls if "wait" in c]
    assert len(waits) == 1
    assert "job.batch/onex-seed-new" in waits[0]
    assert "--for=condition=complete" in waits[0]
    assert calls.index(waits[0]) < calls.index(next(c for c in calls if c[0] == "bash"))


def test_seed_job_that_does_not_complete_fails_signin_and_skips_the_smoke() -> None:
    calls, run = _recording(seed_listing="job.batch/onex-seed-new\n", seed_wait_code=1)
    result = runtime_lab_rollout_check.check("ns", Path("smoke.sh"), "300s", run)
    assert not result.signin_ok
    assert "seed job job.batch/onex-seed-new did not complete" in result.detail
    assert not any(c[0] == "bash" for c in calls)
