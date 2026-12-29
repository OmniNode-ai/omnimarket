# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The topics node_lab_fill_unit_reducer publishes and reads (OMN-28431)."""

from __future__ import annotations

from pathlib import Path

import yaml

import omnimarket.nodes.node_lab_fill_unit_reducer as node


def test_the_state_topic_and_the_refused_route() -> None:
    contract = yaml.safe_load(
        (Path(node.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
    )
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.lab-fill-unit-state-reduced.v1"
    ]
    routed = {route["topic"] for route in contract["handler_routing"]["handlers"]}
    assert routed == set(contract["event_bus"]["subscribe_topics"])
    assert contract["state_io"]["table"] == "lab_fill_workflow_state"
    assert contract["state_io"]["key"] == "plan_unit_key"
