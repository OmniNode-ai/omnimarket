# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC4 is carried by one pin item that claims no delivery.

AC4 is the integrated run in the test runtime. This change does not deliver it.
The pin is a hosted check, so it must fail where the settlement does not exist:
it reads the settlement rules module the later run goes through. A separate
local Done gate item, bound to no criterion, stays failing until the reading of
the integrated run is committed.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-28719.yaml"
PIN_ID = "dod-omn28719-ac4-not-delivered"
READING_ID = "dod-omn28719-ac4-integrated-reading"
SETTLE_RULES = (
    "omnimarket.nodes.node_pr_landing_github_effect.protocols."
    "protocol_pr_landing_window_settle_rules"
)


def _item(item_id: str) -> dict[str, object]:
    data = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return next(item for item in data["dod_evidence"] if item["id"] == item_id)


def test_the_pin_binds_ac4_and_says_it_delivers_nothing() -> None:
    item = _item(PIN_ID)
    assert item["binds_ac"] == ["AC4"]
    assert "not delivered by this change" in str(item["description"])


def test_the_pin_reads_the_rules_the_integrated_run_goes_through() -> None:
    # Absent at the merge base, so the control sees this pin fail there.
    assert importlib.import_module(SETTLE_RULES)


def test_a_local_done_gate_item_keeps_ac4_open_until_the_run_is_read() -> None:
    reading = _item(READING_ID)
    assert reading["execution_scope"] == "local_done_gate"
    assert not reading.get("binds_ac")
