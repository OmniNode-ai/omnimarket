# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A bare method answer is sound code, and local code models are asked to fence it.

OMN-18925. An answer of class methods under a comment line, with no code fence,
was refused as "unexpected indent" although it parses once dedented. Every text
here is invented.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.inference.protocol_config import apply_inference_protocol
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)

pytestmark = pytest.mark.unit

_CHECKS = ("compiles_without_errors", "code_artifact_present")
_METHODS = (
    "    def count(self, piers: list[str]) -> int:\n"
    "        return len(piers)\n"
    "\n"
    "    @classmethod\n"
    "    def empty(cls) -> object:\n"
    "        return cls()\n"
)


def _result(
    answer: str,
    checks: tuple[str, ...] = _CHECKS,
    grounding: str | None = None,
):
    return delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="code_generation",
            llm_response_content=answer,
            dod_deterministic=checks,
            dod_heuristic=(),
            grounding_source=grounding,
        )
    )


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param("# The two methods.\n" + _METHODS, id="comment line"),
        pytest.param("    # Indented.\n\n# Flush.\n" + _METHODS, id="comments, blank"),
        pytest.param("\n" + _METHODS, id="no comment"),
    ],
)
def test_a_bare_method_answer_passes(answer: str) -> None:
    assert _result(answer).failure_reasons == ()


def test_a_fenced_method_answer_under_a_comment_passes() -> None:
    assert _result(f"```python\n# Methods.\n{_METHODS}```").failure_reasons == ()


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param("Here are the methods.\n" + _METHODS, id="prose first"),
        pytest.param("# Methods.\n" + _METHODS + "    def cut(self, a,", id="cut off"),
        pytest.param("# Methods.\n    x = 1\n    print(x)\n", id="statements"),
        pytest.param(
            "# Methods.\n    def f() -> int:\n        return 1\n", id="no self"
        ),
        pytest.param(
            "# Methods.\n" + _METHODS + "def g():\n    return 1\n", id="mixed indents"
        ),
    ],
)
def test_an_unparseable_bare_answer_is_still_refused(answer: str) -> None:
    reasons = _result(answer).failure_reasons
    assert any("does not compile" in reason for reason in reasons)


def test_names_in_a_bare_method_answer_are_still_resolved() -> None:
    answer = "# One.\n    def f(self) -> int:\n        return vanished_helper()\n"
    reasons = _result(
        answer, checks=("names_resolve",), grounding="Write one method."
    ).failure_reasons
    assert any("vanished_helper" in reason for reason in reasons)


_CODE_CLASSES = ("code_generation", "refactor", "test", "validator_generation")


def _system_prompt(model: str, task_type: str) -> str:
    system_prompt, _, _ = apply_inference_protocol(
        system_prompt="Base.", prompt="Write it.", model=model, task_type=task_type
    )
    return system_prompt


# The profile matches by family pattern, so no served model id is named here.
_LAB_MODEL = "a-qwen-coder"


@pytest.mark.parametrize("task_type", _CODE_CLASSES)
def test_a_lab_code_model_is_asked_for_one_fenced_block(task_type: str) -> None:
    assert "one fenced code block" in _system_prompt(_LAB_MODEL, task_type)


@pytest.mark.parametrize(
    ("model", "task_type"),
    [
        (_LAB_MODEL, "document"),
        (_LAB_MODEL, "node_generation"),
        ("vendor/a-qwen-coder", "code_generation"),
        ("another-model", "code_generation"),
    ],
)
def test_other_calls_are_not_asked_for_it(model: str, task_type: str) -> None:
    assert "one fenced code block" not in _system_prompt(model, task_type)
