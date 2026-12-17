# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27767: the owner verdict, contract to bus to typed result."""

from __future__ import annotations

import importlib
import json
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import pytest
import yaml

import omnimarket.nodes.node_landing_pr_owner_verdict_compute as node_package
from omnimarket.nodes.node_landing_pr_owner_verdict_compute.models.model_landing_pr_owner_verdict import (
    ModelLandingPrOwnerVerdictResult,
)
from tests.runtime_local_compat import RuntimeLocal

pytestmark = pytest.mark.unit

NODE_DIR = Path(node_package.__file__).parent
COMMAND_TOPIC = "onex.cmd.omnimarket.landing-pr-owner-verdict-requested.v1"
TERMINAL_TOPIC = "onex.evt.omnimarket.landing-pr-owner-verdict-completed.v1"


def _contract() -> dict[str, Any]:
    return dict(yaml.safe_load((NODE_DIR / "contract.yaml").read_text()))


def test_contract_declares_topics_models_handler_and_entry_point() -> None:
    contract = _contract()
    assert contract["node_type"] == "compute"
    assert contract["runtime_dispatch"]["command_topic"] == COMMAND_TOPIC
    assert contract["event_bus"]["publish_topics"] == [TERMINAL_TOPIC]
    binding = contract["handler"]
    handler_type = getattr(importlib.import_module(binding["module"]), binding["class"])
    assert issubclass(node_package.NodeLandingPrOwnerVerdictCompute, handler_type)
    registered = {e.name: e for e in entry_points(group="onex.nodes")}
    assert registered["node_landing_pr_owner_verdict_compute"].load() is node_package


@pytest.mark.asyncio
async def test_golden_chain_over_the_bus(tmp_path: Path) -> None:
    payload = {
        "now": "2026-12-16T23:46:00Z",
        "tick_at": "2026-12-16T23:45:08Z",
        "pr_reasons": {"repo#1": "worker_running", "repo#2": "head_cap"},
        "leases": {"repo#1": "lease-a"},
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
    assert isinstance(result, ModelLandingPrOwnerVerdictResult)
    assert [(r.pr, r.owner) for r in result.rows] == [
        ("repo#1", "controller"),
        ("repo#2", "no live owner"),
    ]
