# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A program writes everything that follows from the declared fields (OMN-28368 AC1).

Three real contracts of this repository are the input:

* ``node_delegation_escalation_decision_compute``: only plain types;
* ``node_env_sync_alert_effect``: ``list[str]`` and a nullable ``str | null``;
* ``node_pattern_b_broker``: ``enum`` (with members), ``object`` and ``uuid``.

What the table chooses where a contract declares no shape: ``object`` and ``dict`` are a mapping
``dict[str, object]`` because no member is declared; ``list`` and ``array`` are ``list[object]`` and
``tuple`` is ``tuple[object, ...]``; ``list[object]`` is a list of those mappings; an ``enum`` without members is ``str``, so no member is invented.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

from omnimarket.codegen.models import EnumCodegenStatus, ModelCodegenCompleted
from omnimarket.models.model_codegen_spec import ModelCodegenSpec
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.handler_hybrid_codegen_orchestrator import (
    HandlerHybridCodegenOrchestrator,
)
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.program_structure import (
    UnknownFieldTypeError,
    render_decision_frame,
)

_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_CONTRACTS = {
    "node_delegation_escalation_decision_compute": "EscalationDecision",
    "node_env_sync_alert_effect": "EnvSyncAlert",
    "node_pattern_b_broker": "PatternBroker",
}


def _spec(contract_dir: str, node_name: str) -> ModelCodegenSpec:
    contract = yaml.safe_load((_NODES / contract_dir / "contract.yaml").read_text())
    return ModelCodegenSpec(
        node_name=node_name,
        namespace="omninode.services.sample",
        archetype="compute",
        command_topic="onex.cmd.omnimarket.sample-requested.v1",
        terminal_topic="onex.evt.omnimarket.sample-completed.v1",
        owner="OmniNode Platform Team",
        caller_ticket="OMN-28400",
        caller_criterion="AC5",
        inputs=contract["inputs"],
        outputs=contract["outputs"],
        rule="Return the result the request calls for.",
    )


def _annotations(source: str, class_name: str) -> dict[str, str]:
    for node in ast.parse(source).body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {
                item.target.id: ast.unparse(item.annotation)
                for item in node.body
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
            }
    raise AssertionError(f"no class {class_name}")


@pytest.mark.unit
@pytest.mark.parametrize(("contract_dir", "node_name"), _CONTRACTS.items())
def test_program_writes_structure_same_bytes(contract_dir: str, node_name: str) -> None:
    spec = _spec(contract_dir, node_name)
    first = render_decision_frame(spec)
    # A second run on the spec as it arrives off the bus gives the same bytes.
    second = render_decision_frame(
        ModelCodegenSpec.model_validate_json(spec.model_dump_json())
    )
    assert first.model_dump_json().encode() == second.model_dump_json().encode()

    request = f"Model{node_name}Request"
    result = f"Model{node_name}Result"
    assert list(_annotations(first.models_source, request)) == list(spec.inputs)
    assert list(_annotations(first.models_source, result)) == list(spec.outputs)
    assert first.decide_signature == f"def decide(request: {request}) -> {result}:"
    handler = ast.parse(first.handler_imports + first.handler_class)
    assert [n.name for n in handler.body if isinstance(n, ast.ClassDef)] == [
        f"Handler{node_name}",
    ]
    assert not any(
        isinstance(n, ast.FunctionDef) and n.name == "decide" for n in ast.walk(handler)
    )
    namespace: dict[str, object] = {}
    exec(compile(first.models_source, "models", "exec"), namespace)
    assert request in namespace


@pytest.mark.unit
def test_program_writes_structure_type_table() -> None:
    broker = render_decision_frame(_spec("node_pattern_b_broker", "PatternBroker"))
    inputs = _annotations(broker.models_source, "ModelPatternBrokerRequest")
    assert inputs["correlation_id"] == "UUID"
    assert inputs["originator"] == (
        "Literal['omnimarket', 'omnicodex', 'omniclaude', 'opencode']"
    )
    assert inputs["payload"] == "dict[str, object]"
    assert inputs["wait_policy"] == "dict[str, object] | None"
    env = render_decision_frame(_spec("node_env_sync_alert_effect", "EnvSyncAlert"))
    fields = _annotations(env.models_source, "ModelEnvSyncAlertRequest")
    assert fields["log_paths"] == "list[str]"
    assert fields["friction_dir"] == "str | None"
    outputs = _annotations(env.models_source, "ModelEnvSyncAlertResult")
    assert outputs["friction_events"] == "list[dict[str, object]]"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ({"type": "string"}, "str"),
        ({"type": "integer"}, "int"),
        ({"type": "boolean"}, "bool"),
        ({"type": "enum"}, "str"),
        ({"type": "array"}, "list[object]"),
        ({"type": "dict"}, "dict[str, object]"),
        ({"type": "tuple"}, "tuple[object, ...]"),
        ({"type": ["str", "null"]}, "str | None"),
        ({"type": "list[str] | null"}, "list[str] | None"),
    ],
)
def test_program_writes_structure_both_spellings(
    declared: dict[str, object], expected: str
) -> None:
    spec = ModelCodegenSpec(
        node_name="Sample",
        namespace="ns",
        archetype="compute",
        command_topic="onex.cmd.omnimarket.sample-requested.v1",
        terminal_topic="onex.evt.omnimarket.sample-completed.v1",
        owner="OmniNode Platform Team",
        caller_ticket="OMN-28400",
        caller_criterion="AC5",
        inputs={"value": declared},
        outputs={"ok": {"type": "bool"}},
        rule="r",
    )
    source = render_decision_frame(spec).models_source
    assert _annotations(source, "ModelSampleRequest")["value"] == expected


@pytest.mark.unit
def test_program_writes_structure_refuses_an_unknown_type_before_any_model_call() -> (
    None
):
    spec = ModelCodegenSpec(
        node_name="Sample",
        namespace="ns",
        archetype="compute",
        command_topic="onex.cmd.omnimarket.sample-requested.v1",
        terminal_topic="onex.evt.omnimarket.sample-completed.v1",
        owner="OmniNode Platform Team",
        caller_ticket="OMN-28400",
        caller_criterion="AC5",
        inputs={"snapshot": {"type": "ModelSkillTreeSnapshot"}},
        outputs={"ok": {"type": "bool"}},
        rule="r",
    )
    with pytest.raises(UnknownFieldTypeError) as raised:
        render_decision_frame(spec)
    assert (raised.value.field, raised.value.type_name) == (
        "snapshot",
        "ModelSkillTreeSnapshot",
    )
    emitted = HandlerHybridCodegenOrchestrator().handle(spec)
    assert isinstance(emitted, ModelCodegenCompleted)
    assert emitted.status is EnumCodegenStatus.REJECTED_SPEC
    assert "snapshot" in emitted.issues[0]
    assert "ModelSkillTreeSnapshot" in emitted.issues[0]
