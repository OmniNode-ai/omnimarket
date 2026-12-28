# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27778: the located response keeps the exact graded span.

A parent move that carries an optional child move used to be accepted by the
gate and then re-scanned, so the caller received only the child. Ambiguity
(a nested conforming alternative, or a duplicate key) is refused in the first
parse with a typed refusal that still names the parent move and its span.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.delegation import response_contract_conformance as conf
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)

CONTRACT: dict[str, object] = {
    "type": "object",
    "required": ["move"],
    "properties": {
        "move": {"enum": ["left", "right", "up", "down"]},
        "child": {
            "type": "object",
            "properties": {"move": {"enum": ["left", "right", "up", "down"]}},
        },
    },
}

PREAMBLE = "Reasoning: pick a direction. Final: "

# (parent move, child move) synthetic nested cases; the child always differs.
NESTED_CASES = [
    ("left", "right"),
    ("right", "left"),
    ("up", "down"),
    ("down", "up"),
    ("left", "up"),
    ("right", "down"),
]

DUPLICATE_SPANS = [
    '{"move": "left", "move": "right"}',
    '{"move": "up", "move": "up"}',
    '{"move": "down", "child": {"move": "left", "move": "right"}}',
]


def _nested_span(parent: str, child: str) -> str:
    return json.dumps({"move": parent, "child": {"move": child}})


@pytest.mark.unit
@pytest.mark.parametrize(("parent", "child"), NESTED_CASES)
def test_graded_span_preserved_nested(parent: str, child: str) -> None:
    span = _nested_span(parent, child)
    with pytest.raises(conf.ResponseAmbiguityError) as raised:
        conf.locate_schema_conforming_json(PREAMBLE + span, CONTRACT)
    refusal = raised.value
    assert refusal.kind is conf.EnumResponseAmbiguityKind.NESTED_ALTERNATIVE
    assert refusal.span == span
    assert refusal.value == {"move": parent, "child": {"move": child}}


@pytest.mark.unit
@pytest.mark.parametrize("span", DUPLICATE_SPANS)
def test_graded_span_preserved_duplicate_keys(span: str) -> None:
    with pytest.raises(conf.ResponseAmbiguityError) as raised:
        conf.locate_schema_conforming_json(PREAMBLE + span, CONTRACT)
    assert raised.value.kind is conf.EnumResponseAmbiguityKind.DUPLICATE_KEY
    assert raised.value.span == span


@pytest.mark.unit
@pytest.mark.parametrize(("parent", "child"), NESTED_CASES)
def test_ambiguous_response_rejected_first_parse_nested(
    parent: str, child: str
) -> None:
    # Never accepted-then-rescanned: the child is never returned as the answer.
    try:
        conf.locate_schema_conforming_json(
            PREAMBLE + _nested_span(parent, child), CONTRACT
        )
    except conf.ResponseAmbiguityError:
        return
    pytest.fail("ambiguous nested response was accepted")


@pytest.mark.unit
@pytest.mark.parametrize("span", DUPLICATE_SPANS)
def test_ambiguous_response_rejected_first_parse_duplicate(span: str) -> None:
    with pytest.raises(conf.ResponseAmbiguityError):
        conf.locate_schema_conforming_json(span, CONTRACT)


@pytest.mark.unit
def test_unambiguous_response_unchanged_single() -> None:
    located = conf.locate_schema_conforming_json(PREAMBLE + '{"move": "up"}', CONTRACT)
    assert located == ({"move": "up"}, True)


@pytest.mark.unit
def test_unambiguous_response_unchanged_draft_then_answer() -> None:
    located = conf.locate_schema_conforming_json(
        'draft {"move": "left"} final {"move": "down"}', CONTRACT
    )
    assert located == ({"move": "down"}, True)


@pytest.mark.unit
def test_unambiguous_response_unchanged_nonconforming_child() -> None:
    span = '{"move": "up", "child": {"other": 1}}'
    located = conf.locate_schema_conforming_json(PREAMBLE + span, CONTRACT)
    assert located is not None
    assert located[0] == {"move": "up", "child": {"other": 1}}


@pytest.mark.unit
def test_unambiguous_response_unchanged_wrapper_still_found() -> None:
    wrapped: dict[str, object] = {
        "type": "object",
        "required": ["move"],
        "properties": {"move": {"enum": ["left", "right"]}},
        "additionalProperties": False,
    }
    located = conf.locate_schema_conforming_json(
        '{"result": {"move": "right"}}', wrapped
    )
    assert located == ({"move": "right"}, True)
    assert not conf.schema_violation_reasons(located[0], wrapped)


@pytest.mark.unit
def test_unambiguous_response_unchanged_nonconforming_returns_last_parsed() -> None:
    located = conf.locate_schema_conforming_json('{"move": "sideways"}', CONTRACT)
    assert located == ({"move": "sideways"}, True)
    assert conf.locate_schema_conforming_json("no json here", CONTRACT) is None


@pytest.mark.unit
def test_graded_span_braces_inside_text_are_not_a_nested_answer() -> None:
    assert conf.locate_schema_conforming_json(
        '{"example":"{}"}', {"type": "object"}
    ) == ({"example": "{}"}, True)


_MATRIX = "[[1,2],[3,4]]"
_METADATA = '{"move":"left","meta":{"confidence":1}}'


@pytest.mark.unit
@pytest.mark.parametrize(
    ("answer", "schema", "reason"),
    [
        ('{"move":"left","child":{"move":"right"}}', CONTRACT, "nested_alternative"),
        (
            '{"move":"left","meta":{"step":{"move":"right"}}}',
            CONTRACT,
            "nested_alternative",
        ),
        ('{"move":"left","child":{"move":"left"}}', CONTRACT, "nested_alternative"),
        (
            'Final: {"move":"left","children":[{"move":"right"}]}',
            CONTRACT,
            "nested_alternative",
        ),
        ('{"move":"left","move":"right"}', CONTRACT, "duplicate_key"),
        ('{"move":"left","child":{"other":1}}', CONTRACT, None),
        ('{"move":"left"}', CONTRACT, None),
        # A candidate is an alternative only if the *same* contract accepts it.
        (_METADATA, {"type": "object"}, "nested_alternative"),
        (_METADATA, CONTRACT, None),
        (_MATRIX, {"type": "array"}, "nested_alternative"),
        (
            _MATRIX,
            {"type": "array", "items": {"type": "array", "items": {"type": "integer"}}},
            None,
        ),
    ],
)
def test_ambiguous_response_rejected_first_parse_local_port(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    schema: dict[str, object],
    reason: str | None,
) -> None:
    """Exercise extraction, reducer, response evidence and delivery with a fake provider."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("OMNI_HOME", raising=False)
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)

    def effect(request: ModelLlmDelegationCallRequest) -> ModelLlmDelegationCallResult:
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=answer,
            tokens_in=10,
            tokens_out=20,
            latency_ms=5,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        )

    port = LocalDelegationDispatchPort(
        effect_handler=effect,
        evidence_db_path=tmp_path / "attempt.sqlite",
        effect_process_boundary=False,
    )
    outcome = asyncio.run(
        port._run_single_attempt(
            backend=ModelResolvedDelegationBackend(
                backend_id="local-coder",
                model_id="fixture-local-model",
                endpoint_ref="https://local.example/v1/chat/completions",
                tier="local",
                max_tokens=4096,
                timeout_ms=30000,
            ),
            prompt="Choose a move.",
            task_type="code_generation",
            correlation_id=uuid4(),
            max_tokens=256,
            quality_contract_mode="replace_task_class",
            acceptance_criteria=(),
            response_contract=schema,
        )
    )
    gate = outcome.gate_result
    assert gate is not None
    assert gate.passed is (reason is None)
    evidence = outcome.response_contract_evidence
    assert evidence is not None
    assert evidence.validated is gate.passed
    assert outcome.result is not None
    span = answer.removeprefix("Final: ")
    if reason:
        assert any(
            f"AMBIGUOUS_RESPONSE: {reason}" in message and f"span={span!r}" in message
            for message in gate.failure_reasons
        )
        assert outcome.result.content == span
    else:
        assert outcome.result.content is not None
        assert json.loads(outcome.result.content) == json.loads(span)
