# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stored plan keeps ``{python}``; the worker that serves a step substitutes its own interpreter (OMN-24901 AC8)."""

from __future__ import annotations

import json
import sys

import pytest
from temporalio.testing import ActivityEnvironment

from omnimarket.nodes.node_prove_running_workflow import (
    runtime_prove_running as runtime,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.temporal_prove_running import (
    prove_running_step,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.temporal_prove_running_batch import (
    prove_running_batch_step,
)
from omnimarket.nodes.node_prove_running_workflow.models.model_prove_running import (
    ModelProveRunningBatchStepInput,
    ModelProveRunningChange,
    ModelProveRunningStepInput,
)

pytestmark = pytest.mark.unit

PLACEHOLDER = "{python}"
OTHER_CHECKOUT_PYTHON = "/other-checkout/.venv/bin/python"
PRINT_INTERPRETER = [PLACEHOLDER, "-c", "import sys; print(sys.executable)"]

CHANGE = ModelProveRunningChange(
    repository="omnimarket", number=1, merge_sha="a" * 40, target="lab-host"
)


def _stored_argvs() -> dict[str, tuple[str, ...]]:
    """Every step argv the workflows take from a plan, as the plan stores it."""
    cfg = runtime.contract_config()
    line = runtime.build_plan(CHANGE, cfg).steps.model_dump()
    batch = runtime.build_batch_plan(cfg).steps.model_dump()
    return {name: tuple(argv) for name, argv in {**line, **batch}.items()}


def test_every_stored_step_argv_keeps_the_placeholder() -> None:
    argvs = _stored_argvs()

    assert argvs
    assert {name: argv[0] for name, argv in argvs.items()} == dict.fromkeys(
        argvs, PLACEHOLDER
    )


def test_a_schedule_made_from_another_checkout_stores_the_same_step_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = runtime.contract_config()
    here = runtime.build_schedule(cfg, "q").action.args

    monkeypatch.setattr(sys, "executable", OTHER_CHECKOUT_PYTHON)
    there = runtime.build_schedule(cfg, "q").action.args

    assert there == here
    assert OTHER_CHECKOUT_PYTHON not in json.dumps(there)


@pytest.mark.asyncio
async def test_the_line_step_runs_with_the_serving_workers_interpreter() -> None:
    step_input = ModelProveRunningStepInput(
        step="read_status", step_key="k/read_status", change=CHANGE
    )

    output = await ActivityEnvironment().run(
        prove_running_step, PRINT_INTERPRETER, step_input.model_dump_json()
    )

    assert output == sys.executable


@pytest.mark.asyncio
async def test_the_batch_step_runs_with_the_serving_workers_interpreter() -> None:
    step_input = ModelProveRunningBatchStepInput(
        step="read_not_running",
        step_key="k/read_not_running",
        batch_id="k",
        payload="",
        written_at="",
    )

    output = await ActivityEnvironment().run(
        prove_running_batch_step, PRINT_INTERPRETER, step_input.model_dump_json()
    )

    assert output == sys.executable
