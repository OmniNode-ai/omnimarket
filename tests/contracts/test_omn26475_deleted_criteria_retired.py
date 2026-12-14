"""OMN-26475 retires the bindings of criteria its ticket no longer carries.

The ticket carries AC1 to AC4. The contract's AC5 item claims a
criterion deleted from the ticket, so dod-verify reports CRITERIA_DRIFT
until it is retired with a typed supersedes_ac_binding entry.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26475.yaml"
_DELETED = {
    ("dod-omn26475-ac5-shared-overlay", "AC5"),
}


def _retirements() -> set[tuple[str, str]]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    found: set[tuple[str, str]] = set()
    for entry in document["dod_evidence"]:
        for retired in entry.get("supersedes_ac_binding", []):
            assert retired["reason_kind"] == "no_longer_applicable"
            assert retired["reason"]
            assert retired["retired_by"]
            assert retired["retired_at"]
            found.add((retired["item"], retired["label"]))
    return found


def test_the_deleted_ac5_binding_is_retired() -> None:
    assert _retirements() == _DELETED
