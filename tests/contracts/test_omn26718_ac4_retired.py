"""OMN-26718 retires the AC4 binding its live ticket never carried.

The ticket carries AC1 to AC3. The contract's dirty-clone item bound AC4, a
criterion the contract declared on its own, so dod-verify reported
CRITERIA_DRIFT until the binding was retired with a typed entry and the
contract stopped declaring AC4 in its requirements.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26718.yaml"


def _document() -> dict:
    return yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))


def test_the_ac4_binding_is_retired() -> None:
    found = set()
    for entry in _document()["dod_evidence"]:
        for retired in entry.get("supersedes_ac_binding", []):
            assert retired["reason_kind"] == "no_longer_applicable"
            assert retired["reason"]
            found.add((retired["item"], retired["label"]))
    assert found == {("dod-omn26718-dirty-clone-names-paths", "AC4")}


def test_the_requirements_no_longer_declare_ac4() -> None:
    declared = {
        criterion["id"]
        for requirement in _document()["requirements"]
        for criterion in requirement.get("acceptance", [])
    }
    assert "AC4" not in declared
