# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev merge redeploy node declares its trigger and binds the watcher feed handler (OMN-27597).

The contract declared no trigger, so the trigger declaration check refused it, and no contract bound the feed
handler, so the canonical file shape ratchet refused it. Each test reads the real contract file.
"""

from __future__ import annotations

from pathlib import Path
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

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
NODE = "node_dev_merge_redeploy_trigger_effect"
CONTRACT = f"src/omnimarket/nodes/{NODE}/contract.yaml"


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / CONTRACT).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_contract_declares_an_on_demand_command_with_an_owner() -> None:
    dispatch = _contract()["runtime_dispatch"]
    on_demand = ModelRuntimeDispatchTriggers.model_validate(dispatch).on_demand
    assert on_demand is not None, f"{NODE} declares no runtime_dispatch.on_demand"
    assert NODE in on_demand.command
    assert on_demand.owner.strip()


def test_the_trigger_declaration_check_finds_the_declaration() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(CONTRACT,))
    )
    assert result.findings == ()


def test_the_contract_binds_the_watcher_feed_handler() -> None:
    handler = _contract()["feed"]["handler"]
    assert handler["module"] == (
        f"omnimarket.nodes.{NODE}.handlers.handler_dev_merge_watcher_feed"
    )
    assert handler["class"] == "HandlerDevMergeWatcherFeed"
