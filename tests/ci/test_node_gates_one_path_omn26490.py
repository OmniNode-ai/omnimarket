"""One ordered path for a new node's gates (OMN-26490): the trigger check runs before the push, the scaffold passes it."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import yaml

from omnimarket.models.model_generate_node import (
    EnumNodeType,
    ModelGenerateNodeCommand,
)
from omnimarket.nodes.node_generate_node_effect.handlers.handler_generate_node import (
    HandlerGenerateNode,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    ModelTriggerCheckRequest,
)


def _load_pre_commit_config():
    config_path = Path(__file__).resolve().parents[2] / ".pre-commit-config.yaml"
    with open(config_path) as f:
        return yaml.safe_load(f)


def _find_hook(config, hook_id):
    for repo in config.get("repos", []):
        for hook in repo.get("hooks", []):
            if hook.get("id") == hook_id:
                return hook
    return None


def test_node_trigger_declaration_pre_push_hook_exists():
    config = _load_pre_commit_config()
    hook = _find_hook(config, "node-trigger-declaration-pre-push")
    assert hook is not None, (
        "Hook 'node-trigger-declaration-pre-push' not found in .pre-commit-config.yaml"
    )
    assert hook["stages"] == ["pre-push"]
    entry = hook["entry"]
    assert "omnimarket.nodes.node_trigger_declaration_check_effect" in entry
    assert "--changed-since origin/dev" in entry


def test_scaffold_output_passes_trigger_check(tmp_path):
    node_name = "node_probe_gate_effect"
    output_dir = tmp_path / "src" / "omnimarket" / "nodes" / node_name

    command = ModelGenerateNodeCommand(
        correlation_id=uuid4(),
        node_name=node_name,
        node_type=EnumNodeType.EFFECT,
        output_dir=str(output_dir),
    )
    HandlerGenerateNode().handle(command)

    contract_path = output_dir / "contract.yaml"
    assert contract_path.exists(), f"contract.yaml was not generated at {contract_path}"

    contract_text = contract_path.read_text()

    relative_contract_path = f"src/omnimarket/nodes/{node_name}/contract.yaml"

    request = ModelTriggerCheckRequest(
        root=str(tmp_path),
        contracts=(relative_contract_path,),
        all_nodes=False,
    )
    result = HandlerTriggerDeclarationCheck().handle(request)
    assert result.findings == (), (
        f"Unexpected trigger check findings: {result.findings}"
    )

    parsed = yaml.safe_load(contract_text)
    runtime_dispatch = parsed["runtime_dispatch"]
    assert "on_demand" in runtime_dispatch, (
        "contract.yaml missing runtime_dispatch.on_demand"
    )
    on_demand = runtime_dispatch["on_demand"]
    assert on_demand.get("command"), (
        "runtime_dispatch.on_demand.command is empty or missing"
    )
    assert on_demand.get("owner"), (
        "runtime_dispatch.on_demand.owner is empty or missing"
    )
