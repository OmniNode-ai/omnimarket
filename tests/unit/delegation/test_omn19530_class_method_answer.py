# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A method answered with the indent of its class is sound code (OMN-19530).

Runs 4aa2577e and 96ddb292 asked for methods of a class, were answered with those
methods indented as in the class, and were refused as "unexpected indent" on
every attempt. The answers here have that shape; every text is invented.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)

pytestmark = pytest.mark.unit

_CHECKS = ("compiles_without_errors", "code_artifact_present")
_METHOD = '''    async def count(self, piers: list[str]) -> int:
        """Count the piers.

        An empty list has none.
        """
        return len(piers)
'''
_SECOND = "\n    @classmethod\n    def empty(cls) -> object:\n        return cls()\n"


def _failures(answer: str) -> tuple[str, ...]:
    return delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="code_generation",
            llm_response_content=answer,
            dod_deterministic=_CHECKS,
            dod_heuristic=(),
        )
    ).failure_reasons


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_METHOD, id="one method"),
        pytest.param(_METHOD + _SECOND, id="two methods, one decorated"),
        pytest.param("\n" + _METHOD, id="a blank line first"),
    ],
)
@pytest.mark.parametrize("tag", ["python", ""])
def test_methods_with_their_class_indent_pass(tag: str, body: str) -> None:
    assert _failures(f"```{tag}\n{body}```") == ()


def test_a_method_block_beside_a_module_block_passes() -> None:
    module = "```python\ndef helper() -> int:\n    return 1\n```"
    assert _failures(f"```python\n{_METHOD}```\n\n{module}") == ()


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("    x = 1\n    print(x)\n", id="indented statements"),
        pytest.param("    def helper() -> int:\n        return 1\n", id="no instance"),
        pytest.param(_METHOD + "    x = 1\n", id="a method and a statement"),
        pytest.param(_METHOD.replace("len(piers)", "len(piers"), id="broken inside"),
        pytest.param(_METHOD + "def helper():\n    return 1\n", id="mixed indents"),
    ],
)
def test_other_indented_or_broken_code_is_still_refused(body: str) -> None:
    reasons = _failures(f"```python\n{body}```")
    assert any("does not compile" in reason for reason in reasons)
