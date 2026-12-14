# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18645's contract binds the ruling-lookup test to a criterion the live ticket carries.

The hosted repo-evidence control runs only checks that bind a criterion, so a
contract whose test item binds none reads "zero bound checks". The declared
criterion is the live ticket's own AC1 line, word for word; the lab readback
stays a local_done_gate item with no bound criterion.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-18645.yaml"
_TEST_FILE = (
    "tests/unit/nodes/node_work_ledger_query_effect/test_ruling_lookup_omn18645.py"
)
_AC1_HEAD = (
    "AC1: the omniclaude PreToolUse guard (or the pre-push hook) surfaces every "
    "RULING row appended to the ledger after the lane's own CLAIM timestamp"
)


def _contract() -> dict[str, Any]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _items() -> list[dict[str, Any]]:
    items = _contract()["dod_evidence"]
    assert isinstance(items, list)
    return items


def _criteria() -> dict[str, str]:
    found: dict[str, str] = {}
    for requirement in _contract().get("requirements", []):
        for criterion in requirement.get("acceptance", []):
            found[criterion["id"]] = criterion["statement"]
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
        assert set(item["binds_ac"]) <= set(declared), item["id"]
        commands = " ".join(str(c["check_value"]) for c in item["checks"])
        named = [
            t for t in commands.split() if t.startswith("tests/") and t.endswith(".py")
        ]
        assert named, item["id"]
        for test_file in named:
            assert (_CONTRACT.parents[1] / test_file).is_file(), (item["id"], test_file)
    bound_commands = " ".join(
        str(c["check_value"]) for item in bound for c in item["checks"]
    )
    assert _TEST_FILE in bound_commands


def test_declared_criterion_is_the_live_ticket_line_not_a_widened_one() -> None:
    declared = _criteria()
    assert set(declared) == {"AC1", "AC2", "AC3", "AC4", "AC5", "AC6"}
    assert declared["AC1"].startswith(_AC1_HEAD)


def test_live_read_is_a_local_done_gate_item_binding_nothing() -> None:
    local = [i for i in _items() if i.get("execution_scope") == "local_done_gate"]
    assert local
    for item in local:
        assert not item.get("binds_ac"), item["id"]


def test_pinned_criteria_accompany_the_lookup_the_change_adds() -> None:
    """The AC2-AC6 pins sit beside the lookup module this change adds.

    The pins are bookkeeping only; reading the lookup's own form list ties the
    item to source the merge base lacks, so its must-fail control fails there.
    """
    from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_ruling_lookup import (
        RULING_LOOKUP_FORMS,
    )

    assert RULING_LOOKUP_FORMS == ("lane", "row_ref")
    pins = [i for i in _items() if i["id"] == "dod-omn18645-ac2-ac6-pins"]
    assert len(pins) == 1
    records = _contract()["context"]["ac_binding_provenance"][pins[0]["id"]]
    assert [b["label"] for b in records] == [
        "AC2",
        "AC3",
        "AC4",
        "AC5",
        "AC6",
    ]


def test_no_item_carries_an_ac_bindings_key_the_records_live_in_context() -> None:
    """The repo bans ``ac_bindings`` on an item; the records sit under ``context``."""
    assert all("ac_bindings" not in item for item in _items())
    provenance = _contract()["context"]["ac_binding_provenance"]
    assert set(provenance) == {
        "dod-omn18645-ruling-lookup",
        "dod-omn18645-ac2-ac6-pins",
    }
    item_ids = {item["id"] for item in _items()}
    assert set(provenance) <= item_ids
    for records in provenance.values():
        for record in records:
            assert len(record["criterion_hash"]) == 64
