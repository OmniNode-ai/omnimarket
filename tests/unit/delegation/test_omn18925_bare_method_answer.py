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
import yaml

from omnimarket.handlers.routing.routing_tiers_path import (
    ROUTING_TIERS_PACKAGED_DEFAULT_PATH,
)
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


def test_an_answer_cut_off_inside_its_fence_is_refused() -> None:
    reasons = _result("```python\ndef f() -> int:\n    return 1\nx = 2").failure_reasons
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


def _declared_model_ids(tier_name: str) -> tuple[str, ...]:
    """The model ids the packaged routing tiers declare for one tier."""
    declared = yaml.safe_load(ROUTING_TIERS_PACKAGED_DEFAULT_PATH.read_text("utf-8"))
    ids = {
        model["id"]
        for tier in declared["tiers"]
        if tier["name"] == tier_name
        for model in tier["models"]
    }
    assert ids, f"routing tiers declare no model for tier {tier_name}"
    return tuple(sorted(ids))


# The lab's Muse rung comes from a lane overlay, not the packaged tiers, so its
# served id is spelled here.
_LAB_MODELS = (*_declared_model_ids("local"), "Muse-Glimmer-1.5-30B")
_CLOUD_MODELS = _declared_model_ids("cheap_cloud")


@pytest.mark.parametrize("task_type", _CODE_CLASSES)
@pytest.mark.parametrize("model", _LAB_MODELS)
def test_a_lab_code_model_is_asked_for_one_fenced_block(
    model: str, task_type: str
) -> None:
    assert "one fenced code block" in _system_prompt(model, task_type)


@pytest.mark.parametrize(
    ("model", "task_type"),
    [
        *((model, "document") for model in _LAB_MODELS),
        *((model, "node_generation") for model in _LAB_MODELS),
        *((f"vendor/{model}", "code_generation") for model in _LAB_MODELS),
        *((model, "code_generation") for model in _CLOUD_MODELS),
    ],
)
def test_other_calls_are_not_asked_for_it(model: str, task_type: str) -> None:
    assert "one fenced code block" not in _system_prompt(model, task_type)
