# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-19377: contracts/OMN-19377.yaml binds AC1 to AC5.

The contract once listed only AC2 while the ticket carries AC1 to AC5. AC1 to
AC4 are bound by test_passes checks; AC5 is a post-deploy reading of the dev
lane, claimed by a local_done_gate command item that the hosted verifier skips. Its
statement is not repeated in the contract because it names a private host.
These tests read the contract the way the criteria-drift check does: every live
criterion is claimed by a dod_evidence item.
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


def test_ac5_is_bound_by_a_local_done_gate_command_item() -> None:
    entries = _bound(_load()).get(POST_DEPLOY, [])
    assert entries, f"{POST_DEPLOY} is bound by no dod_evidence item"
    for entry in entries:
        assert entry.get("execution_scope") == "local_done_gate", entry["id"]
        assert {c["check_type"] for c in entry["checks"]} == {"command"}, entry["id"]
        assert any(
            "onex.cmd.deploy.rebuild-requested.v1" in c["check_value"]
            for c in entry["checks"]
        ), entry["id"]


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
