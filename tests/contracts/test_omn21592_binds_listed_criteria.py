# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21592: every criterion id referenced in the contract falls within AC1 to AC13.

The live ticket lists only AC1 through AC13; AC14 does not exist. This test
guards against a contract that binds or declares a criterion the ticket never
carried.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-21592.yaml"
VALID_AC_IDS: set[str] = {f"AC{i}" for i in range(1, 14)}


def _document() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_all_referenced_ac_ids_are_within_ac1_to_ac13() -> None:
    """Every id in requirements[*].acceptance[*].id and every id in each
    dod_evidence item's binds_ac must be in {AC1..AC13}."""
    doc = _document()

    acceptance_ids: set[str] = {
        ac["id"]
        for req in doc.get("requirements", [])
        for ac in req.get("acceptance", [])
    }
    assert acceptance_ids <= VALID_AC_IDS, (
        f"Acceptance ids outside AC1-AC13: {acceptance_ids - VALID_AC_IDS}"
    )

    for item in doc.get("dod_evidence", []):
        binds: list[str] = item.get("binds_ac") or []
        out_of_range = set(binds) - VALID_AC_IDS
        assert not out_of_range, (
            f"Item {item['id']} binds criteria outside AC1-AC13: {out_of_range}"
        )


def test_boot_hotload_prove_running_item_has_non_empty_binds_ac() -> None:
    """The dod_evidence item with id 'dod-omn21592-boot-hotload-prove-running'
    must carry a non-empty binds_ac list."""
    doc = _document()
    item = next(
        (
            i
            for i in doc.get("dod_evidence", [])
            if i["id"] == "dod-omn21592-boot-hotload-prove-running"
        ),
        None,
    )
    assert item is not None, (
        "Missing dod_evidence item dod-omn21592-boot-hotload-prove-running"
    )
    binds_ac = item.get("binds_ac")
    assert binds_ac, (
        "Item dod-omn21592-boot-hotload-prove-running has empty or missing binds_ac"
    )
