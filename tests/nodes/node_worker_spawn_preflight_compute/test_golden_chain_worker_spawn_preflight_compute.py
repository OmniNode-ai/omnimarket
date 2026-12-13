# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of the worker spawn preflight node (OMN-26027): contract, entry point, bus run, error chain."""

from __future__ import annotations

import importlib
import json
from importlib.metadata import entry_points
from pathlib import Path

import pytest
import yaml
from omnibase_core.enums.enum_workflow_result import EnumWorkflowResult
from pydantic import ValidationError

import omnimarket.nodes.node_worker_spawn_preflight_compute as node_package
from omnimarket.nodes.node_worker_spawn_preflight_compute.models.model_worker_spawn_preflight import (
    ModelWorkerSpawnPreflightRequest,
    ModelWorkerSpawnPreflightResult,
)
from tests.runtime_local_compat import RuntimeLocal

pytestmark = pytest.mark.unit

NODE_DIR = Path(node_package.__file__).parent
COMMAND_TOPIC = "onex.cmd.omnimarket.worker-spawn-preflight-requested.v1"
TERMINAL_TOPIC = "onex.evt.omnimarket.worker-spawn-preflight-completed.v1"


def test_contract_declares_topics_models_handler_and_entry_point() -> None:
    contract = dict(yaml.safe_load((NODE_DIR / "contract.yaml").read_text()))
    assert contract["runtime_dispatch"]["command_topic"] == COMMAND_TOPIC
    assert "event_bus" not in contract
    binding = contract["handler"]
    handler_type = getattr(importlib.import_module(binding["module"]), binding["class"])
    assert issubclass(node_package.NodeWorkerSpawnPreflightCompute, handler_type)
    for side, model in (
        ("input_model", ModelWorkerSpawnPreflightRequest),
        ("output_model", ModelWorkerSpawnPreflightResult),
    ):
        declared = getattr(
            importlib.import_module(contract[side]["module"]), contract[side]["name"]
        )
        assert declared is model
    registered = {e.name: e for e in entry_points(group="onex.nodes")}
    assert registered["node_worker_spawn_preflight_compute"].load() is node_package


@pytest.mark.asyncio
async def test_error_chain_over_the_bus_fails_without_a_result(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        ModelWorkerSpawnPreflightRequest.model_validate({"environment": 5})
    refused = RuntimeLocal(
        workflow_path=NODE_DIR / "contract.yaml",
        input_path=tmp_path / "bad.json",
        state_root=tmp_path / "state-bad",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )
    (tmp_path / "bad.json").write_text(json.dumps({"environment": 5}))
    assert await refused.run_async() is EnumWorkflowResult.FAILED
    assert refused.handler_result is None


def test_contract_declares_its_outputs_terminal_event_trigger_and_lifecycle() -> None:
    """The contract names every output state, its terminal event, who triggers it, and that it is not yet wired."""
    contract = dict(yaml.safe_load((NODE_DIR / "contract.yaml").read_text()))
    assert set(contract["outputs"]) == {"admitted", "refusals", "message"}
    assert contract["terminal_event"] == TERMINAL_TOPIC
    on_demand = contract["runtime_dispatch"]["on_demand"]
    assert on_demand["command"]
    assert on_demand["owner"]
    assert contract["lifecycle"] == "experimental"
