# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily handler is bound by the node contract (OMN-27588, Canonical File Shape)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml


@pytest.mark.unit
def test_handler_work_ledger_daily_is_contract_bound_and_importable() -> None:
    """The daily handler module is named by a handler binding in contract.yaml,
    is importable, and defines HandlerWorkLedgerDaily.

    Pins the Canonical File Shape rule (handler_outside_node): a handler_*.py
    is refused unless some contract.yaml has handler.module naming it.
    """
    contract_path = (
        Path(__file__).resolve().parents[4]
        / "src"
        / "omnimarket"
        / "nodes"
        / "node_work_ledger_copy_effect"
        / "contract.yaml"
    )
    assert contract_path.is_file(), f"contract.yaml not found at {contract_path}"

    with contract_path.open("r", encoding="utf-8") as fh:
        contract = yaml.safe_load(fh)

    assert isinstance(contract, dict), "contract.yaml did not parse to a dict"

    # Recursively walk the document and collect every dict value found under
    # a key named "handler" that carries a string "module" entry.
    collected_modules: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "handler" and isinstance(value, dict):
                    module = value.get("module")
                    if isinstance(module, str):
                        collected_modules.append(module)
                _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(contract)

    target_module = (
        "omnimarket.nodes.node_work_ledger_copy_effect"
        ".handlers.handler_work_ledger_daily"
    )
    assert target_module in collected_modules, (
        f"Expected handler.module {target_module!r} to appear in contract.yaml, "
        f"but collected modules were: {collected_modules}"
    )

    # Assert the module is importable and defines HandlerWorkLedgerDaily.
    mod = importlib.import_module(target_module)
    assert hasattr(mod, "HandlerWorkLedgerDaily"), (
        f"Module {target_module!r} does not define class HandlerWorkLedgerDaily"
    )
