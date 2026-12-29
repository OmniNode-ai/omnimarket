# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_merge_test_durations: folder order to collect, plan order to start."""

from __future__ import annotations

import types
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_merge_test_durations import NodeMergeTestDurations
from omnimarket.nodes.node_merge_test_durations.handlers.handler_merge_test_durations import (
    pytest_collection_modifyitems,
    pytest_configure,
)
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


def test_a_collected_file_written_with_a_dot_folder_keeps_its_rank() -> None:
    """A leading ``./`` on a collected file still matches its planned rank."""
    result = NodeMergeTestDurations().handle(
        ModelTestOrderRequest(
            planned_files=("tests/test_b.py", "tests/test_a.py"),
            item_files=("./tests/test_a.py", "./tests/test_b.py"),
        )
    )
    assert result.item_order == (1, 0)


def test_item_paths_are_read_from_the_folder_pytest_was_started_in(
    tmp_path: Path,
) -> None:
    """Item paths are made relative to the invocation directory, not the root."""
    config = types.SimpleNamespace(
        args=["tests/test_b.py", "tests/test_a.py"],
        invocation_params=types.SimpleNamespace(dir=tmp_path),
        rootpath=tmp_path.parent,
    )
    pytest_configure(config)
    assert config.args == ["tests/test_a.py", "tests/test_b.py"]
    items = [
        types.SimpleNamespace(path=tmp_path / "tests/test_a.py"),
        types.SimpleNamespace(path=tmp_path / "tests/test_b.py"),
    ]
    first, second = items
    pytest_collection_modifyitems(config, items)
    assert items == [second, first]


def test_the_request_refuses_a_key_it_does_not_declare() -> None:
    """An undeclared key is rejected instead of silently dropped."""
    with pytest.raises(ValidationError):
        ModelTestOrderRequest.model_validate({"planned_files": [], "item_file": []})
