# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract of node_contract_bound_checks_compute names its published topic and outputs."""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.nodes.node_contract_bound_checks_compute.handlers import (
    handler_contract_bound_checks_compute as handler_module,
)

_TOPICS = [
    "onex.evt.omnimarket.contract-bound-checks-counted.v1",
]


def test_contract_names_the_published_topic() -> None:
    path = Path(handler_module.__file__).parents[1]
    text = (path / "contract.yaml").read_text(encoding="utf-8")
    contract = yaml.safe_load(text)
    assert contract["event_bus"]["publish_topics"] == _TOPICS
    assert contract["terminal_event"] == _TOPICS[0]
    assert list(contract["outputs"]) == [
        "bound_checks",
        "items",
    ]
