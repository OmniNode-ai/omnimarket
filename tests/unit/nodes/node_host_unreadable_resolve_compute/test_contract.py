# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract validation for node_host_unreadable_resolve_compute (OMN-27076)."""

import importlib
from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_host_unreadable_resolve_compute as node_package

pytestmark = [pytest.mark.unit]

CONTRACT = yaml.safe_load(
    (Path(node_package.__file__).resolve().parent / "contract.yaml").read_text()
)


def test_contract_names_a_pure_compute_node_with_a_real_handler() -> None:
    assert CONTRACT["name"] == "node_host_unreadable_resolve_compute"
    assert CONTRACT["node_type"] == "COMPUTE_GENERIC"
    block = CONTRACT["handler"]
    cls = getattr(importlib.import_module(block["module"]), block["class"])
    assert callable(cls.handle)
    assert CONTRACT["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
