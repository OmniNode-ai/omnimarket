# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The slot effect's contract: topics, handler, and the seam to the orchestrator (OMN-24027)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
CMD_TOPIC = "onex.cmd.omnimarket.branch-deploy-slot-requested.v1"
EVT_TOPIC = "onex.evt.omnimarket.branch-deploy-slot-completed.v1"


def contract(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((NODES / node / "contract.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def test_topics_and_terminal_event() -> None:
    doc = contract("node_branch_deploy_slot_effect")
    assert doc["event_bus"] == {
        "subscribe_topics": [CMD_TOPIC],
        "publish_topics": [EVT_TOPIC],
    }
    assert doc["terminal_event"] == EVT_TOPIC
    assert doc["node_type"] == "effect"


def test_handler_and_models_resolve() -> None:
    doc = contract("node_branch_deploy_slot_effect")
    handler = doc["handler"]
    assert getattr(importlib.import_module(handler["module"]), handler["class"])
    for key in ("input_model", "output_model"):
        model = doc[key]
        assert getattr(importlib.import_module(model["module"]), model["name"])


def test_the_orchestrator_reads_the_topic_this_node_publishes() -> None:
    orchestrator = contract("node_branch_deploy_orchestrator")
    assert EVT_TOPIC in orchestrator["event_bus"]["subscribe_topics"]
    assert CMD_TOPIC in orchestrator["event_bus"]["publish_topics"]
    routed = {h["topic"]: h for h in orchestrator["handler_routing"]["handlers"]}
    assert routed[EVT_TOPIC]["event_model"]["name"] == "ModelBranchDeploySlotResult"
