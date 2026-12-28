# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain for node_merge_test_durations: contract to handler to typed result."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_CONTRACT = _ROOT / "src/omnimarket/nodes/node_merge_test_durations/contract.yaml"


def test_golden_chain_orders_a_shard_through_the_declared_handler() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    declared = contract["handler"]
    handler = getattr(importlib.import_module(declared["module"]), declared["class"])
    models = importlib.import_module(contract["input_model"]["module"])
    request = getattr(models, contract["input_model"]["name"])(
        planned_files=("tests/z/test_long.py", "tests/a_test.py"),
        item_files=("tests/a_test.py", "tests/z/test_long.py"),
    )

    result = handler().handle(request)

    assert result.collection_files == ("tests/a_test.py", "tests/z/test_long.py")
    assert result.item_order == (1, 0)


def test_the_declared_caller_loads_the_handler_module() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    (caller,) = contract["runtime_dispatch"]["callers"]
    text = (_ROOT / caller["path"]).read_text(encoding="utf-8")
    assert f"-p {contract['handler']['module']}" in text
