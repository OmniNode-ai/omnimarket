# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill's one-shot handler: the plan step, then the launch step, run in order in this process.

The Temporal workflow runs the same two steps as activities on a schedule; this handler is the contract's
``handle(request) -> result`` entry for a direct (non-scheduled) run. The last output line of a step is its answer, and
the plan step's answer is the launch step's stdin, as in the workflow.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable

from omnimarket.nodes.node_lab_fill_temporal_effect.models import (
    ModelLabFillRunResult,
    ModelLabFillTemporalPlan,
)

StepRunner = Callable[[tuple[str, ...], str, dict[str, str]], str]

DIRECT_RUN_ID = "direct"


def run_step(argv: tuple[str, ...], stdin: str, env: dict[str, str]) -> str:
    completed = subprocess.run(
        argv,
        input=stdin,
        capture_output=True,
        text=True,
        env={**os.environ, **env},
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"step {argv[0]} exited {completed.returncode}: {completed.stderr.strip()[-400:]}"
        )
    lines = completed.stdout.strip().splitlines()
    return lines[-1] if lines else ""


class HandlerLabFillRun:
    def __init__(self, runner: StepRunner = run_step) -> None:
        self._runner = runner

    def handle(self, request: ModelLabFillTemporalPlan) -> ModelLabFillRunResult:
        plan_output = self._runner(request.plan_argv, "", request.step_env)
        launch_output = self._runner(request.launch_argv, plan_output, request.step_env)
        return ModelLabFillRunResult(
            workflow_id=DIRECT_RUN_ID,
            plan_output=plan_output,
            launch_output=launch_output,
        )
