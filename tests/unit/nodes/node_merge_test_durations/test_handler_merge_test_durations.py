# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_merge_test_durations: folder order to collect, plan order to start."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_merge_test_durations import NodeMergeTestDurations
from omnimarket.nodes.node_merge_test_durations.models import ModelTestOrderRequest

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_merge_test_durations"
)


def test_collects_in_folder_order_and_starts_in_plan_order() -> None:
    planned = ("tests/sub/test_b.py", "tests/test_c.py", "tests/sub/test_a.py")
    collected = (
        "tests/sub/test_a.py",
        "tests/sub/test_b.py",
        "tests/sub/test_b.py",
        "tests/test_c.py",
    )
    result = NodeMergeTestDurations().handle(
        ModelTestOrderRequest(planned_files=planned, item_files=collected)
    )
    assert result.collection_files == tuple(sorted(planned))
    assert result.item_order == (1, 2, 3, 0)


def test_a_test_outside_the_plan_starts_last() -> None:
    result = NodeMergeTestDurations().handle(
        ModelTestOrderRequest(
            planned_files=("./tests/test_b.py::test_x",),
            item_files=("tests/test_z.py", "tests/test_b.py"),
        )
    )
    assert result.item_order == (1, 0)


def test_contract_names_the_handler_and_its_models() -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    assert contract["handler"]["class"] == "HandlerMergeTestDurations"
    assert contract["input_model"]["name"] == "ModelTestOrderRequest"
    assert contract["output_model"]["name"] == "ModelTestOrderResult"
