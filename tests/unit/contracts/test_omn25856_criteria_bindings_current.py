# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25856: ticket contracts read current against their tickets' criteria.

The hourly closer reported criteria drift on OMN-26121, OMN-26678 and OMN-25912:
a contract bound criteria the live ticket no longer carries. Each fixture is the
ticket's acceptance-criteria block as it stood when the bindings were re-read;
the check is dod_verify's own ``compare_criteria`` over the committed contract.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_FIXTURES = Path(__file__).parent / "fixtures_omn25856"

# OMN-25912 AC1 to AC5 are bound by the omnibase_infra contract; the closer unions
# the contracts of every repository, so those labels are not drift here.
_OWNED_ELSEWHERE = {"OMN-25912": {"AC1", "AC2", "AC3", "AC4", "AC5"}}
_PUBLISHER_RETIREMENTS = {
    ("dod-omn25912-publisher-one-client", "AC6"),
    ("dod-omn25912-publisher-shared-across-threads", "AC6"),
}


def _drift(ticket: str) -> list[str]:
    contract = yaml.safe_load((_ROOT / "contracts" / f"{ticket}.yaml").read_text())
    body = (_FIXTURES / f"criteria_{ticket}.txt").read_text()
    items = contract["dod_evidence"]
    pins = extract_criteria_pins(contract, items)
    if pins is None:
        # The publisher contract has no local criteria after both claims retire.
        assert ticket == "OMN-25912", f"{ticket} carries no criteria"
        retirements = resolve_retirements(items)
        assert not retirements.refused
        assert retirements.pairs.issuperset(_PUBLISHER_RETIREMENTS)
        return []
    found = compare_criteria(pins, ticket, body)[0]
    return [
        f"{d.kind.value}:{d.label}"
        for d in found
        if not (
            d.kind.value == "added" and d.label in _OWNED_ELSEWHERE.get(ticket, set())
        )
    ]


@pytest.mark.parametrize(
    "ticket",
    ["OMN-26121", "OMN-26678", "OMN-25912", "OMN-25856", "OMN-13967", "OMN-20001"],
)
def test_contract_reads_current_against_ticket_criteria(ticket: str) -> None:
    assert _drift(ticket) == []


def test_control_a_dropped_label_is_reported() -> None:
    contract = yaml.safe_load((_ROOT / "contracts" / "OMN-26678.yaml").read_text())
    body = (_FIXTURES / "criteria_OMN-26678.txt").read_text()
    body = "\n".join(
        line for line in body.splitlines() if not line.startswith("- [ ] AC3")
    )
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    found = compare_criteria(pins, "OMN-26678", body)[0]
    assert [f"{d.kind.value}:{d.label}" for d in found] == ["deleted:AC3"]


_LIVE_BINDINGS = {
    "OMN-13967": {
        "AC1": {"dod-omn-13967-ac1"},
        "AC2": {"dod-omn-13967-ac2"},
        "AC3": {"dod-omn-13967-ac3", "dod-omn-13967-retire-ac4"},
    },
    "OMN-20001": {
        "AC1": {"dod-omn20001-event-identity"},
        "AC2": {"dod-omn20001-projection-oracle"},
        "AC3": {"dod-omn20001-question-state"},
        "AC4": {"dod-omn20001-writer-shape"},
        "AC5": {"dod-omn20001-pins-step-tests", "dod-omn20001-retire-deleted-criteria"},
    },
}


@pytest.mark.parametrize("ticket", sorted(_LIVE_BINDINGS))
def test_each_live_criterion_is_bound_by_its_own_items_only(ticket: str) -> None:
    contract = yaml.safe_load((_ROOT / "contracts" / f"{ticket}.yaml").read_text())
    items = contract["dod_evidence"]
    retirements = resolve_retirements(items)
    assert not retirements.refused
    bound: dict[str, set[str]] = {}
    for item in items:
        for label in item.get("binds_ac", []):
            if (item["id"], label) not in retirements.pairs:
                bound.setdefault(label, set()).add(item["id"])
    assert bound == _LIVE_BINDINGS[ticket]


def test_omn20001_statements_and_delivers_are_the_live_ticket_criteria() -> None:
    contract = yaml.safe_load((_ROOT / "contracts" / "OMN-20001.yaml").read_text())
    body = (_FIXTURES / "criteria_OMN-20001.txt").read_text()
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    # An empty base judges every acceptance statement against the ticket's text.
    assert compare_criteria(pins, "OMN-20001", body, base_statements=())[0] == ()
    assert contract["delivers"] == ["AC1", "AC2", "AC3", "AC4", "AC5"]


@pytest.mark.parametrize("ticket", ["OMN-13967", "OMN-20001", "OMN-25856"])
def test_pre_commit_hook_runs_for_a_change_to_the_contract(ticket: str) -> None:
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text())
    (files,) = [
        hook["files"]
        for repo in config["repos"]
        for hook in repo["hooks"]
        if hook["id"] == "closer-criteria-bindings"
    ]
    assert re.search(files, f"contracts/{ticket}.yaml")


def test_local_done_gate_items_bind_no_criterion() -> None:
    """The hosted dod-verify cannot run a local Done gate control, so it refuses
    ("the control could not run, a control that did not run is not a pass") any
    item that both carries that scope and binds a criterion label."""
    contract = yaml.safe_load((_ROOT / "contracts" / "OMN-25856.yaml").read_text())
    bound = [
        item["id"]
        for item in contract["dod_evidence"]
        if item.get("execution_scope") == "local_done_gate" and item.get("binds_ac")
    ]
    assert bound == []


def _ac5_local_read_defects(contract: dict) -> list[str]:
    items = {item["id"]: item for item in contract["dod_evidence"]}
    item = items.get("dod-omn25856-ac5-6335-merged")
    if item is None:
        return ["the local Done gate read of omnimarket 6335 is absent"]
    defects = []
    if item.get("execution_scope") != "local_done_gate":
        defects.append("the 6335 read is not scoped to the local Done gate")
    command = " ".join(c.get("check_value", "") for c in item["checks"])
    if "OmniNode-ai/omnimarket#6335" not in command or "MERGED" not in command:
        defects.append("the 6335 read does not require the MERGED state")
    return defects


def test_ac5_is_read_at_the_local_gate_and_bound_by_this_hosted_shape_test() -> None:
    contract = yaml.safe_load((_ROOT / "contracts" / "OMN-25856.yaml").read_text())
    assert _ac5_local_read_defects(contract) == []
    bound = {
        item["id"]
        for item in contract["dod_evidence"]
        if "AC5" in item.get("binds_ac", [])
        and item.get("execution_scope") != "local_done_gate"
        and all(c["check_type"] == "test_passes" for c in item["checks"])
    }
    assert "dod-omn25856-ac5-hosted-shape" in bound


def test_control_a_missing_or_misscoped_6335_read_is_found() -> None:
    assert _ac5_local_read_defects({"dod_evidence": []}) != []
    planted = {
        "dod_evidence": [
            {
                "id": "dod-omn25856-ac5-6335-merged",
                "checks": [{"check_value": "true"}],
            }
        ]
    }
    assert len(_ac5_local_read_defects(planted)) == 2


_WIRING_CI_STEP = "name: Closer criteria bindings"
_WIRING_HOOK = "id: closer-criteria-bindings"


def _ac5_wiring_defects(ci_text: str, precommit_text: str) -> list[str]:
    """The AC5 hosted shape is a gate only while CI and pre-commit both run it.

    The hosted verifier lays the head's contracts and tests over the merge base,
    so a test that reads only those files passes there too; ci.yml and the
    pre-commit configuration are not laid over it, so reading them gives the
    verifier's control a base-side failure.
    """
    defects = []
    if _WIRING_CI_STEP not in ci_text:
        defects.append("ci.yml has no Closer criteria bindings step")
    if _WIRING_HOOK not in precommit_text:
        defects.append(
            "the pre-commit configuration has no closer-criteria-bindings hook"
        )
    return defects


def test_ac5_hosted_shape_is_wired_into_ci_and_pre_commit() -> None:
    ci = (_ROOT / ".github" / "workflows" / "ci.yml").read_text()
    pre_commit = (_ROOT / ".pre-commit-config.yaml").read_text()
    assert _ac5_wiring_defects(ci, pre_commit) == []


def test_control_ac5_unwired_ci_and_pre_commit_are_found() -> None:
    assert len(_ac5_wiring_defects("jobs: {}", "repos: []")) == 2
    assert _ac5_wiring_defects(_WIRING_CI_STEP, "x " + _WIRING_HOOK) == []
