# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The judge is told to check every rule the request states (OMN-28295).

The classes are read from the task-class contract, so a text class added without
this wording fails here. The review class keeps its own measured diff prompt and
summarization keeps the contract prompt, which measured better on its recorded set.
"""

from __future__ import annotations

from importlib.resources import files

import pytest
import yaml

from omnimarket.models.delegation.wire.model_answer_gate_request import (
    EnumAnswerGateKind,
)
from omnimarket.nodes.node_delegation_answer_gate_compute.handlers.handler_delegation_answer_gate import (
    resolve_answer_gate_kind,
)
from omnimarket.nodes.node_delegation_answer_gate_compute.handlers.judge_selection import (
    render_judge_prompt,
)

pytestmark = pytest.mark.unit


def _text_classes() -> list[str]:
    text = (
        files("omnimarket")
        .joinpath("configs", "task_class_contracts.v1.yaml")
        .read_text(encoding="utf-8")
    )
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, dict) and "complexity_contract" in value:
                    found.add(str(key))
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(yaml.safe_load(text))
    return sorted(
        name
        for name in found
        if resolve_answer_gate_kind(name) is EnumAnswerGateKind.TEXT
    )


def test_the_recorded_classes_are_text_classes() -> None:
    assert {"document", "reasoning"} <= set(_text_classes())


@pytest.mark.parametrize(
    "task_type", [c for c in _text_classes() if c not in ("review", "summarization")]
)
def test_judge_prompt_checks_every_rule_the_request_states(task_type: str) -> None:
    system, user = render_judge_prompt(
        instruction="", source="the request", answer="the reply", task_type=task_type
    )
    prompt = system.lower()
    assert "every rule the request states" in prompt
    assert "word and sentence counts" in prompt
    assert "exclude or not to count" in prompt
    assert "do not count sentences or words" not in prompt
    assert "do not add a rule the request does not state" in prompt
    assert '"accept": true or false' in prompt
    assert user == "SOURCE:\nthe request\n\nANSWER:\nthe reply"
