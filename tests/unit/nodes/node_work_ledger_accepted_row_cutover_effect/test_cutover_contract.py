# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cutover node binds both handlers from its own contract (OMN-25630, L12)."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_work_ledger_accepted_row_cutover_effect as node

pytestmark = pytest.mark.unit

CONTRACT = Path(node.__file__).parent / "contract.yaml"


def test_both_operations_route_to_a_handler_class_that_exists() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    routed = {
        h["operation"]: (h["handler_module"], h["handler"]["name"])
        for h in contract["handler_routing"]["handlers"]
    }
    assert set(routed) == {
        "work_ledger_accepted_row_bootstrap",
        "work_ledger_republish_old_topics",
    }
    for module, name in routed.values():
        assert hasattr(importlib.import_module(module), name)


def test_failing_control_a_missing_handler_class_is_not_found() -> None:
    module = importlib.import_module(
        "omnimarket.nodes.node_work_ledger_accepted_row_cutover_effect.handlers.handler_work_ledger_republish_old_topics"
    )
    assert not hasattr(module, "HandlerThatDoesNotExist")
