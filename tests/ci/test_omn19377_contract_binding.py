# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-19377: contracts/OMN-19377.yaml binds AC1 to AC4.

The contract once listed only AC2 while the ticket carries AC1 to AC5. AC1 to
AC4 are bound by test_passes checks. AC5 is a post-deploy reading of the dev
lane that hosted CI cannot reach, so the contract neither declares nor claims it.
These tests read the contract the way the criteria-drift check does: every
declared criterion is claimed by a dod_evidence item.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "contracts" / "OMN-19377.yaml"
BOUND = ("AC1", "AC2", "AC3", "AC4")
POST_DEPLOY = "AC5"


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "contracts/OMN-19377.yaml must be a mapping"
    return loaded


def _declared(contract: dict[str, Any]) -> set[str]:
    return {
        str(acceptance["id"])
        for requirement in contract["requirements"]
        for acceptance in requirement["acceptance"]
    }


def _bound(contract: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    bound: dict[str, list[dict[str, Any]]] = {}
    for entry in contract["dod_evidence"]:
        for label in entry.get("binds_ac") or []:
            bound.setdefault(str(label), []).append(entry)
    return bound


def test_contract_declares_ac1_to_ac4() -> None:
    contract = _load()
    assert contract["ticket_id"] == "OMN-19377"
    assert _declared(contract) == set(BOUND)


@pytest.mark.parametrize("label", BOUND)
def test_every_declared_criterion_is_bound_to_a_test_passes_check(label: str) -> None:
    entries = _bound(_load()).get(label, [])
    assert entries, f"{label} is bound by no dod_evidence item"
    for entry in entries:
        kinds = {check["check_type"] for check in entry["checks"]}
        assert "test_passes" in kinds, f"{entry['id']} has no test_passes check"


def test_every_item_runs_on_the_hosted_verifier_and_binds_a_declared_criterion() -> (
    None
):
    """The hosted verifier runs no local_done_gate item, at the head or at the base.

    A scoped item makes its base control "could not run", which refuses the
    whole contract. AC5 is a post-deploy reading of the dev lane the hosted
    verifier cannot reach, so the contract does not claim it.
    """
    contract = _load()
    declared = _declared(contract)
    for entry in contract["dod_evidence"]:
        assert entry.get("execution_scope") != "local_done_gate", entry["id"]
        assert set(entry.get("binds_ac") or []) <= declared, entry["id"]
        assert POST_DEPLOY not in (entry.get("binds_ac") or []), entry["id"]


def test_test_passes_checks_use_the_plain_pytest_shape() -> None:
    for entry in _load()["dod_evidence"]:
        for check in entry["checks"]:
            if check["check_type"] != "test_passes":
                continue
            parts = shlex.split(check["check_value"])
            assert parts[:3] == ["uv", "run", "pytest"], check["check_value"]
            assert "--frozen" not in parts
            assert "-k" not in parts
            target = parts[3]
            assert target.startswith("tests/"), check["check_value"]
            assert (REPO_ROOT / target.split("::")[0]).is_file()
