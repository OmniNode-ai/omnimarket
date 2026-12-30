# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract shape of node_hook_install_silence_alert_effect.

The node declares handler_routing for its operation, and imports no other
node's models package: the hook install and ledger row models it reads are the
shared ones under omnimarket.models.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[3]
_NODE = _ROOT / "src/omnimarket/nodes/node_hook_install_silence_alert_effect"
_SIBLING_MODELS_IMPORT = re.compile(
    r"from\s+omnimarket\.nodes\.(node_[a-z0-9_]+)\.[\w.]*models[\w.]*\s+import"
)


def _sibling_model_imports(source: str, own_node: str) -> list[str]:
    return [n for n in _SIBLING_MODELS_IMPORT.findall(source) if n != own_node]


def test_contract_declares_handler_routing_for_its_operation() -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text())
    routing = contract["handler_routing"]
    assert routing["routing_strategy"] == "operation_match"
    operations = {h["operation"] for h in routing["handlers"]}
    assert "hook_install_silence_alert" in operations
    for entry in routing["handlers"]:
        module_file = (
            _ROOT / "src" / (entry["handler_module"].replace(".", "/") + ".py")
        )
        assert module_file.is_file(), entry["handler_module"]


def test_node_imports_no_other_nodes_models() -> None:
    offenders: dict[str, list[str]] = {}
    for path in sorted(_NODE.rglob("*.py")):
        found = _sibling_model_imports(path.read_text(), _NODE.name)
        if found:
            offenders[str(path.relative_to(_ROOT))] = found
    assert offenders == {}


def test_reach_in_detector_flags_a_sibling_models_import() -> None:
    bad = "from omnimarket.nodes.node_other_effect.models.model_x import ModelX\n"
    good = "from omnimarket.models.hook_install_emission import ModelHookInstall\n"
    assert _sibling_model_imports(bad, "node_hook_install_silence_alert_effect") == [
        "node_other_effect"
    ]
    assert _sibling_model_imports(good, "node_hook_install_silence_alert_effect") == []
