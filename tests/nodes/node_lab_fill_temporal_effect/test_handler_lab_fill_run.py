# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's handler has the canonical ``handle(request) -> result`` the runtime dogfood audit invokes."""

from __future__ import annotations

import importlib
from pathlib import Path

import yaml

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_lab_fill_run import (
    HandlerLabFillRun,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models import (
    ModelLabFillRunResult,
    ModelLabFillTemporalPlan,
)

_CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_lab_fill_temporal_effect/contract.yaml"
)


def test_the_contract_handler_class_has_a_handle_method() -> None:
    handler = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))["handler"]
    cls = getattr(importlib.import_module(handler["module"]), handler["class"])
    assert callable(getattr(cls, "handle", None))


def test_handle_runs_plan_then_launch_with_the_plan_answer_on_stdin() -> None:
    calls: list[tuple[tuple[str, ...], str]] = []

    def runner(argv: tuple[str, ...], stdin: str, env: dict[str, str]) -> str:
        calls.append((argv, stdin))
        return "PLAN-ANSWER" if argv[0] == "plan" else "LAUNCHED"

    plan = ModelLabFillTemporalPlan(
        task_queue="q", plan_argv=("plan", "--x"), launch_argv=("launch",)
    )
    result = HandlerLabFillRun(runner=runner).handle(plan)
    assert isinstance(result, ModelLabFillRunResult)
    assert calls == [(("plan", "--x"), ""), (("launch",), "PLAN-ANSWER")]
    assert (result.plan_output, result.launch_output) == ("PLAN-ANSWER", "LAUNCHED")
