# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27725: the ask writer, contract to entry point to a written ask row."""

from __future__ import annotations

import asyncio
import importlib
import json
from importlib.metadata import entry_points
from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_operator_ask_register_effect as node_package
from omnimarket.nodes.node_operator_ask_register_effect import (
    runtime_operator_ask_register_write as runtime,
)
from omnimarket.nodes.node_operator_ask_register_effect.models.model_operator_ask_write import (
    ModelOperatorAskWriteRequest,
)
from tests.nodes.node_operator_ask_register_effect.test_operator_ask_register_write import (
    FakeAppender,
    _handle,
    _row,
)

pytestmark = pytest.mark.unit

NODE_DIR = Path(node_package.__file__).parent


def test_contract_declares_topics_handler_and_entry_point() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    binding = contract["handler_routing"]["handlers"][0]
    handler_type = getattr(
        importlib.import_module(binding["handler"]["module"]),
        binding["handler"]["name"],
    )
    assert issubclass(node_package.NodeOperatorAskRegisterEffect, handler_type)
    assert binding["topic"] in contract["event_bus"]["subscribe_topics"]
    assert contract["terminal_event"] in contract["event_bus"]["publish_topics"]
    # The written-ask output state the contract declares (state-coverage gate).
    assert contract["terminal_event"] == "onex.evt.omnimarket.operator-ask-written.v1"
    names = {e.name for e in entry_points(group="onex.nodes")}
    assert "node_operator_ask_register_effect" in names


def test_golden_chain_writes_one_ask_row_and_reads_back_its_owner_cell() -> None:
    fake = FakeAppender()
    request = ModelOperatorAskWriteRequest.model_validate(
        {"now": "2026-12-16T22:54:00Z", "rows": [_row("A1")]}
    )
    result = asyncio.run(_handle(fake, request))
    assert [(r.row_id, r.action, r.appended) for r in result.rows] == [
        ("A1", "ASK", True)
    ]
    assert fake.text.count("| MSG |") == 1


def test_runtime_reports_unreadable_input_with_exit_two(tmp_path: Path) -> None:
    missing = tmp_path / "none.json"
    assert runtime.main(["--input", str(missing)]) == 2
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"now": "x"}))
    assert runtime.main(["--input", str(bad)]) == 2


def test_request_defaults_come_from_the_contract() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    declared = contract["config"]["operator_ask_register_write"]
    request = ModelOperatorAskWriteRequest.model_validate(
        {"now": "2026-12-16T22:54:00Z", "rows": []}
    )
    assert request.reask_hours == declared["reask_hours"]
    assert request.append_timeout_s == declared["append_timeout_s"]
