# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27725: the ask register, contract to bus to typed result."""

from __future__ import annotations

import importlib
import json
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import pytest
import yaml

import omnimarket.nodes.node_operator_ask_register_compute as node_package
from omnimarket.nodes.node_operator_ask_register_compute.models.model_operator_ask_register import (
    ModelOperatorAskRegisterResult,
)
from tests.runtime_local_compat import RuntimeLocal

pytestmark = pytest.mark.unit

NODE_DIR = Path(node_package.__file__).parent
COMMAND_TOPIC = "onex.cmd.omnimarket.operator-ask-register-requested.v1"
TERMINAL_TOPIC = "onex.evt.omnimarket.operator-ask-register-completed.v1"


def _contract() -> dict[str, Any]:
    return dict(yaml.safe_load((NODE_DIR / "contract.yaml").read_text()))


def test_contract_declares_topics_models_handler_and_entry_point() -> None:
    contract = _contract()
    assert contract["node_type"] == "compute"
    assert contract["runtime_dispatch"]["command_topic"] == COMMAND_TOPIC
    assert contract["event_bus"]["publish_topics"] == [TERMINAL_TOPIC]
    binding = contract["handler"]
    handler_type = getattr(importlib.import_module(binding["module"]), binding["class"])
    assert issubclass(node_package.NodeOperatorAskRegisterCompute, handler_type)
    registered = {e.name: e for e in entry_points(group="onex.nodes")}
    assert registered["node_operator_ask_register_compute"].load() is node_package


@pytest.mark.asyncio
async def test_golden_chain_over_the_bus(tmp_path: Path) -> None:
    payload = {
        "now": "2026-12-16T22:54:00Z",
        "rows": [
            {
                "row_id": "A1",
                "subject": "s",
                "step": "operator",
                "command": "do it",
                "ticket": "T-1",
            }
        ],
    }
    input_path = tmp_path / "request.json"
    input_path.write_text(json.dumps(payload))
    runtime = RuntimeLocal(
        workflow_path=NODE_DIR / "contract.yaml",
        input_path=input_path,
        state_root=tmp_path / "state",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )
    await runtime.run_async()
    result = runtime.handler_result
    assert isinstance(result, ModelOperatorAskRegisterResult)
    assert [(a.row_id, a.action) for a in result.actions] == [("A1", "ASK")]
