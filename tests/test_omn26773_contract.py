# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-26773.yaml binds only checks the hosted repo-evidence job can control.

The hosted job runs each bound check at the head and at the merge base and refuses a bound item scoped
``local_done_gate`` ("the control could not run, a control that did not run is not a pass"). The lab proof of
the placed Codex lane stays in the contract as an unbound local item; the bound AC1 item carries the test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26773.yaml"


def _items() -> list[dict[str, Any]]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    items: list[dict[str, Any]] = document["dod_evidence"]
    return items


def test_no_bound_item_is_scoped_to_the_local_done_gate() -> None:
    offenders = [
        item["id"]
        for item in _items()
        if item.get("execution_scope") == "local_done_gate" and item.get("binds_ac")
    ]
    assert offenders == []


def test_the_local_lab_proof_item_is_still_declared() -> None:
    local = [i for i in _items() if i.get("execution_scope") == "local_done_gate"]
    assert [i["id"] for i in local] == [
        "dod-omn26773-integration-proof-placed-codex-lane"
    ]


def test_ac1_is_bound_to_the_node_test() -> None:
    bound = [i for i in _items() if "AC1" in (i.get("binds_ac") or [])]
    assert [i["id"] for i in bound] == ["dod-omn26773-overlay-keys-and-brief-accepted"]
