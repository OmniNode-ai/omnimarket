# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26871's contract binds the closer's own test to a criterion it carries.

The hosted repo-evidence control runs only checks that bind a criterion, so a
contract whose test item binds none reads "zero bound checks". The live read on a
lab host stays a local_done_gate item with no bound criterion.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26871.yaml"
_TEST_FILES = (
    "tests/nodes/node_ticket_closer_scheduled_effect/test_ticket_bus_call.py",
    "tests/nodes/node_ticket_closer_scheduled_effect/test_bound_profile.py",
)


def _contract() -> dict[str, object]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _items() -> list[dict[str, object]]:
    items = _contract()["dod_evidence"]
    assert isinstance(items, list)
    return items


def _criteria() -> set[str]:
    found: set[str] = set()
    for requirement in _contract().get("requirements", []):  # type: ignore[attr-defined]
        for criterion in requirement.get("acceptance", []):
            found.add(criterion["id"])
    return found


def test_hosted_test_item_binds_a_declared_criterion() -> None:
    bound = [
        item
        for item in _items()
        if item.get("binds_ac") and item.get("execution_scope") != "local_done_gate"
    ]
    assert bound, (
        "no hosted item binds a criterion: the control reads zero bound checks"
    )
    declared = _criteria()
    assert declared
    for item in bound:
        assert set(item["binds_ac"]) <= declared, item["id"]  # type: ignore[arg-type]
        commands = " ".join(str(c["check_value"]) for c in item["checks"])  # type: ignore[attr-defined]
        for test_file in _TEST_FILES:
            assert test_file in commands, (item["id"], test_file)


def test_live_read_is_a_local_done_gate_item_binding_nothing() -> None:
    local = [i for i in _items() if i.get("execution_scope") == "local_done_gate"]
    assert local
    for item in local:
        assert not item.get("binds_ac"), item["id"]
        command = " ".join(str(item["checks"][0]["check_value"]).split())  # type: ignore[index]
        assert "lab-work run" in command
        assert '--omnibase-path "$PWD"' in command
        assert "--bus-lane dev" in command
