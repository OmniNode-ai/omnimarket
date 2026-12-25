# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The milestone effect node is an onex.nodes entry point and its contract binds the handler."""

from importlib import import_module
from importlib.metadata import entry_points
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_standup_milestone_effect import node as node_module
from omnimarket.nodes.node_standup_milestone_effect.handlers.handler_standup_milestone import (
    HandlerStandupMilestone,
)
from omnimarket.nodes.node_standup_milestone_effect.models import (
    ModelStandupMilestoneRequest,
    ModelStandupMilestoneResult,
)

pytestmark = pytest.mark.unit

NAME = "node_standup_milestone_effect"


def test_the_node_is_an_entry_point() -> None:
    names = {e.name for e in entry_points(group="onex.nodes")}
    assert NAME in names


def test_the_contract_binds_the_handler_and_its_models() -> None:
    contract = yaml.safe_load(
        (Path(node_module.__file__).parent / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    handler = contract["handler"]
    assert (
        getattr(import_module(handler["module"]), handler["class"])
        is HandlerStandupMilestone
    )
    assert handler["input_model"].endswith(ModelStandupMilestoneRequest.__name__)
    assert handler["output_model"].endswith(ModelStandupMilestoneResult.__name__)
    assert contract["name"] == NAME
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}


def test_the_node_class_carries_its_contract_path() -> None:
    assert node_module.NodeStandupMilestoneEffect.contract_path.is_file()
