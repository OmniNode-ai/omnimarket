# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27052: the installed-wheel import check nodes pass the repository's own node gates.

The two nodes shipped with contracts that the trigger declaration check, the node
drift gate and the state coverage gate each refused. Each test reads the real
contract file and runs the repository's own check over it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models.model_trigger_declaration_check import (
    ModelTriggerCheckRequest,
)

pytestmark = [pytest.mark.unit]

ROOT = Path(__file__).resolve().parents[2]
COMPUTE = "node_installed_wheel_import_check_compute"
EFFECT = "node_installed_wheel_import_check_effect"
NODES = (COMPUTE, EFFECT)


def _contract(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load(
        (ROOT / "src" / "omnimarket" / "nodes" / node / "contract.yaml").read_text(
            "utf-8"
        )
    )
    assert isinstance(loaded, dict)
    return loaded


def _script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("node", NODES)
def test_the_contract_declares_an_on_demand_command_with_an_owner(node: str) -> None:
    dispatch = _contract(node)["runtime_dispatch"]
    on_demand = ModelRuntimeDispatchTriggers.model_validate(dispatch).on_demand
    assert on_demand is not None
    assert node in on_demand.command
    assert on_demand.owner.strip()


def test_the_trigger_declaration_check_finds_both_declarations() -> None:
    contracts = tuple(f"src/omnimarket/nodes/{n}/contract.yaml" for n in NODES)
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=contracts)
    )
    assert result.findings == ()


@pytest.mark.parametrize("node", NODES)
def test_the_node_drift_gate_does_not_call_the_node_unwired(node: str) -> None:
    drift = _script("validate_node_drift")
    contract = _contract(node)
    unwired = drift._orphan_node_classification(contract) == "UNWIRED_NODE"
    assert not unwired or drift._contract_lifecycle(contract) in {
        "experimental",
        "deprecated",
    }


def test_the_state_coverage_gate_covers_the_declared_output() -> None:
    coverage = _script("validate_state_coverage")
    result = coverage.validate_node(
        ROOT / "src" / "omnimarket" / "nodes" / COMPUTE,
        baseline=set(),
        strict=True,
        test_corpus=coverage._load_test_corpus(),
    )
    assert result.uncovered == []


def test_the_compute_contract_output_is_the_result_the_handler_returns() -> None:
    from omnimarket.models.installed_wheel_import_check import (
        ModelInstalledWheelImportCheckInput,
    )
    from omnimarket.nodes.node_installed_wheel_import_check_compute.handlers.handler_installed_wheel_import_check import (
        HandlerInstalledWheelImportCheck,
    )

    assert set(_contract(COMPUTE)["outputs"]) == {"result"}
    facts = ModelInstalledWheelImportCheckInput(
        wheel_modules=("demo.mod",),
        shipped_packages=("demo",),
        declared_distributions=(),
        stdlib_modules=("sys",),
    )
    result = HandlerInstalledWheelImportCheck().handle(facts)
    assert result.passed
