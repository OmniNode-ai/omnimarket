"""OMN-26316 retires the bindings of criteria its ticket no longer carries.

The ticket carries AC1 to AC4. The contract still claims AC5 to AC8, so dod-verify
reports CRITERIA_DRIFT until each claim is retired with a typed
supersedes_ac_binding entry. Its lab-work proof item also names its dev bus lane
and workspace root, which the runtime Done verifier does not set.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26316.yaml"
_DELETED = {
    ("dod-omn26316-gate-batch-completion-tests", "AC5"),
    *(
        (f"dod-omn26316-hygiene-{part}", label)
        for part in ("unit-a", "unit-b", "unit-c", "chain-a", "chain-b", "chain-c")
        for label in ("AC6", "AC7")
    ),
    ("dod-omn26316-goal-check-trigger", "AC8"),
}


def _document() -> dict:
    return yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))


def test_the_deleted_bindings_are_retired() -> None:
    found: set[tuple[str, str]] = set()
    for entry in _document()["dod_evidence"]:
        for retired in entry.get("supersedes_ac_binding", []):
            assert retired["reason_kind"] == "no_longer_applicable"
            assert retired["reason"]
            assert retired["retired_by"]
            assert retired["retired_at"]
            found.add((retired["item"], retired["label"]))
    assert found == _DELETED


def test_the_lab_work_proof_names_lane_and_workspace() -> None:
    commands = [
        " ".join(str(check["check_value"]).split())
        for entry in _document()["dod_evidence"]
        for check in entry.get("checks", [])
        if "lab-work run" in str(check.get("check_value", ""))
    ]
    assert commands
    for command in commands:
        assert "--bus-lane dev" in command
        assert '--omnibase-path "$PWD"' in command
