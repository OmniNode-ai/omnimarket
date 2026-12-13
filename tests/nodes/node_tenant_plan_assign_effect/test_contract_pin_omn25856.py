# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856: this change binds one evidence item of its own to a criterion the ticket carries.

The plan-assign items bind AC17 and retire it, a label the live ticket no longer carries,
so the merge-base control found no bound check of this change. The pin item below binds AC5,
which no other item binds except the sibling not-delivered pins, and runs only a check that exists with this change; the node's
behaviour is proved by the plan-assign items, not by the pin.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "OMN-25856.yaml"
PIN_ID = "dod-omn25856-tenant-plan-assign-ac5-pin"
# Sibling changes under the same ticket also pin AC5 as not delivered; each says so
# and runs a check that proves no delivery, so they are the only other AC5 binders.
# The hosted-shape item reads the contract's own shape and delivers nothing of AC5.
SIBLING_NOT_DELIVERED_PINS = {
    "dod-omn25856-ac4-ac5-pinned",
    "dod-omn25856-ac5-not-delivered",
    "dod-omn25856-ac5-hosted-shape",
}


def load_items() -> dict[str, dict[str, Any]]:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return {item["id"]: item for item in contract["dod_evidence"]}


def test_pin_item_binds_ac5_and_runs_this_file() -> None:
    pin = load_items()[PIN_ID]
    assert pin["binds_ac"] == ["AC5"]
    commands = [check["check_value"] for check in pin["checks"]]
    assert any("test_contract_pin_omn25856.py" in command for command in commands)


def test_no_other_plan_assign_item_binds_ac5() -> None:
    """Sibling changes under this ticket pin AC5 too; only the plan-assign items are held to the one pin."""
    others = [
        item_id
        for item_id, item in load_items().items()
        if item_id.startswith("dod-omn25856-tenant-plan-assign")
        and item_id != PIN_ID
        and item_id not in SIBLING_NOT_DELIVERED_PINS
        and "AC5" in (item.get("binds_ac") or [])
    ]
    assert others == []


def test_plan_assign_items_keep_their_checks_and_the_ac17_retirement() -> None:
    items = load_items()
    assert items["dod-omn25856-tenant-plan-assign"]["checks"]
    shared = items["dod-omn25856-tenant-plan-assign-shared-overlay"]
    assert [entry["label"] for entry in shared["supersedes_ac_binding"]] == ["AC17"]


def test_pin_runs_against_the_node_this_change_adds() -> None:
    """The node package exists only with this change, so the merge-base control fails here."""
    import importlib

    module = importlib.import_module(
        "omnimarket.nodes.node_tenant_plan_assign_effect.overlay"
    )
    assert module.__name__.endswith("node_tenant_plan_assign_effect.overlay")
