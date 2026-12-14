# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The soak reader is a pure compute node with its own contract and declared topics (OMN-27237)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_soak_reader_compute"
)


def test_the_contract_names_a_pure_node_with_declared_topics() -> None:
    contract: dict[str, Any] = yaml.safe_load((NODE / "contract.yaml").read_text("utf-8"))
    assert contract["node_type"] == "compute"
    assert contract["descriptor"]["purity"] == "pure"
    topics = contract["event_bus"]
    assert topics["subscribe_topics"] == [contract["runtime_dispatch"]["command_topic"]]
    assert topics["publish_topics"] == [contract["terminal_event"]]
    entry = contract["handler_routing"]["handlers"][0]
    assert entry["event_model"]["name"] == contract["input_model"].rpartition(".")[2]
