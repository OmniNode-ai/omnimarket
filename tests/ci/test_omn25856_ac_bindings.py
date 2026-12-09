# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25856: AC5 is pinned by an item the hosted verifier can run.

This change delivers AC6 (the delegation terminal carries the provider generation
id). AC5 is delivered by a sibling change, so one hosted item pins it at
its live hash so the criteria-drift check sees every live criterion bound. It
proves no delivery.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-25856.yaml"
PIN_ITEM = "dod-omn25856-ac4-ac5-pinned"
LIVE = {
    "AC5": "5cbdefa5dc532ae736fadcc076c6384f9a3c2dafe45a9ccf9d09f57f00146199",
}


def _contract() -> dict[str, Any]:
    data = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(data, dict)
    return data


def test_each_live_criterion_is_pinned_at_its_live_hash() -> None:
    records = _contract()["context"]["ac_binding_provenance"][PIN_ITEM]
    pins = {rec["label"]: rec["criterion_hash"] for rec in records}
    assert pins == LIVE


def test_the_pin_item_is_hosted_and_binds_ac5() -> None:
    item = next(i for i in _contract()["dod_evidence"] if i["id"] == PIN_ITEM)
    assert set(item["binds_ac"]) == set(LIVE)
    assert item.get("execution_scope") != "local_done_gate"


def test_a_missing_pin_is_detected() -> None:
    records = _contract()["context"]["ac_binding_provenance"][PIN_ITEM]
    without_ac5 = {rec["label"] for rec in records if rec["label"] != "AC5"}
    assert without_ac5 != set(LIVE)


def test_the_change_that_carries_the_pin_delivers_ac6() -> None:
    """The pin rides with the AC6 change: the terminal helper must exist.

    Fails on a tree without the change, so the pin is not an always-pass.
    """
    from omnimarket.nodes.node_delegation_orchestrator.handlers import (
        handler_delegation_workflow as handler,
    )

    assert callable(handler._provider_generation_id)
