# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node is found by discovery with the intended handler, request and result."""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from importlib.metadata import EntryPoint, entry_points
from importlib.resources import files
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

NODE = "node_ci_overflow_reducer"
HANDLER = "HandlerCiOverflowReducer"
RECORDS = "omnimarket.models.ci_overflow"


def _nodes() -> list[EntryPoint]:
    return list(entry_points(group="onex.nodes"))


def _contract(package: str) -> str:
    return (files(package) / "contract.yaml").read_text(encoding="utf-8")


def _discover(found: list[EntryPoint], read: Callable[[str], str]) -> Any:
    matches = [item for item in found if item.name == NODE]
    assert len(matches) == 1, "entry point of the node is missing"
    contract = yaml.safe_load(read(matches[0].value))
    assert contract["node_type"] == "reducer", "not a reducer"
    declared = contract["handler_routing"]["handlers"][0]
    assert declared["handler"]["name"] == HANDLER, "contract names another class"
    assert declared["input_model"] == f"{RECORDS}.ModelOverflowReduceRequest"
    assert declared["output_model"] == f"{RECORDS}.ModelOverflowReduction"
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    return getattr(import_module(declared["handler"]["module"]), HANDLER)


def test_overflow_reducer_is_discovered() -> None:
    assert _discover(_nodes(), _contract)()


def test_overflow_reducer_discovery_refuses_a_missing_entry_point() -> None:
    without = [item for item in _nodes() if item.name != NODE]
    with pytest.raises(AssertionError, match="entry point"):
        _discover(without, _contract)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (f"name: {HANDLER}", "name: HandlerSomethingElse", "another class"),
        ("node_type: reducer", "node_type: compute", "not a reducer"),
    ],
)
def test_overflow_reducer_discovery_refuses_a_planted_contract(
    old: str, new: str, message: str
) -> None:
    text = _contract(f"omnimarket.nodes.{NODE}")
    assert old in text
    with pytest.raises(AssertionError, match=message):
        _discover(_nodes(), lambda _: text.replace(old, new))
