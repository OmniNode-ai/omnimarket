# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27026's contract pins AC2 without claiming to deliver it.

The h051 readback is a local_done_gate item that binds nothing, because the
hosted control cannot run it. AC2 is bound by a pin item whose check is this
file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-27026.yaml"


def _items() -> list[dict[str, Any]]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    items = document["dod_evidence"]
    assert isinstance(items, list)
    return items


def test_ac2_is_bound_by_the_pin_item() -> None:
    pins = [i for i in _items() if i["id"] == "dod-omn27026-ac2-pin"]
    assert len(pins) == 1
    assert pins[0]["binds_ac"] == ["AC2"]
    assert pins[0].get("execution_scope") != "local_done_gate"
    assert "test_omn27026_contract_pins_ac2.py" in pins[0]["checks"][0]["check_value"]


def test_local_done_gate_items_bind_nothing() -> None:
    local = [i for i in _items() if i.get("execution_scope") == "local_done_gate"]
    assert {i["id"] for i in local} == {
        "dod-omn27026-ac1-integration-proof",
        "dod-omn27026-ac2-h051-exit",
    }
    for item in local:
        assert not item.get("binds_ac"), item["id"]


def test_pin_stands_beside_the_delivered_ac1_producer() -> None:
    """The pin is only true next to the change's own delivery: the schedule node.

    At the merge base the schedule node does not exist, so this fails there and
    the hosted control reads the pin item as a check that can fail.
    """
    nodes = _CONTRACT.parents[1] / "src" / "omnimarket" / "nodes"
    schedule = yaml.safe_load(
        (nodes / "node_ask_done_check_schedule_compute" / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    effect = yaml.safe_load(
        (nodes / "node_ask_done_check_effect" / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert schedule["terminal_event"] == effect["runtime_dispatch"]["command_topic"]
