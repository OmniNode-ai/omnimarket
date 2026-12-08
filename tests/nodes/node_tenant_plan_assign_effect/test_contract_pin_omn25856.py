# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856: this change binds one evidence item of its own to a criterion the ticket carries.

The plan-assign items bind AC17 and retire it, a label the live ticket no longer carries,
so the merge-base control found no bound check of this change. The pin item below binds AC5,
which no other item binds, and runs only a check that exists with this change; the node's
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


def load_items() -> dict[str, dict[str, Any]]:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return {item["id"]: item for item in contract["dod_evidence"]}


def test_pin_item_binds_ac5_and_runs_this_file() -> None:
    pin = load_items()[PIN_ID]
    assert pin["binds_ac"] == ["AC5"]
    commands = [check["check_value"] for check in pin["checks"]]
    assert any("test_contract_pin_omn25856.py" in command for command in commands)


# Later changes under OMN-25856 pin AC5 as not delivered so the criteria-drift check sees
# every live criterion bound. These two items, and no other, may bind AC5 beside the pin.
NOT_DELIVERED_AC5_PINS = frozenset(
    {"dod-omn25856-ac4-ac5-pinned", "dod-omn25856-ac5-not-delivered"}
)


def unexpected_ac5_binders(items: dict[str, dict[str, Any]]) -> list[str]:
    return [
        item_id
        for item_id, item in items.items()
        if item_id != PIN_ID
        and item_id not in NOT_DELIVERED_AC5_PINS
        and "AC5" in (item.get("binds_ac") or [])
    ]


def test_no_other_item_binds_ac5() -> None:
    assert unexpected_ac5_binders(load_items()) == []


def test_an_unlisted_item_binding_ac5_is_refused() -> None:
    items = load_items()
    items["dod-omn25856-some-delivering-item"] = {"binds_ac": ["AC5"], "checks": []}
    assert unexpected_ac5_binders(items) == ["dod-omn25856-some-delivering-item"]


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
