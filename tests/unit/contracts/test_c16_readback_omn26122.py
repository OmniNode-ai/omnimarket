# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The committed C16 readback names the red's cause and holds the green reading its contract binds."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

RECORD = (
    Path(__file__).resolve().parents[3]
    / "contracts/evidence/OMN-26122/c16-readback.json"
)


def refusals(record: dict[str, Any]) -> list[str]:
    """Name each criterion the record fails to hold; an empty list means it holds all three."""
    found: list[str] = []
    cause = record.get("ac1_cause", {})
    failures = cause.get("newest_failure_text", [])
    if not cause.get("summary") or not failures:
        found.append("AC1: no cause or no failure text")
    for failure in failures:
        if not isinstance(failure.get("run_id"), int) or not failure.get("line"):
            found.append("AC1: a failure line carries no run id or no text")
    green = record.get("ac2_green_runs", {})
    if green.get("conclusion") != "success":
        found.append("AC2: the newest run does not read success")
    if any(state != "success" for state in green.get("jobs", {}).values()):
        found.append("AC2: a job of the newest run is not success")
    if any(state != "PASS" for state in green.get("steps", {}).values()):
        found.append("AC2: a graded step of the newest run is not PASS")
    clauses = record.get("ac2_clause_table", {})
    if clauses.get("removed_assertions") != []:
        found.append("AC2: the clause table lists a removed assertion")
    if "R-DELEG-11" not in clauses.get("kept_on_origin_dev", []):
        found.append("AC2: a kept clause is missing")
    for retired in clauses.get("retired_facts_not_restored", []):
        if not retired.get("retired_by"):
            found.append("AC2: a retired fact names no ruling")
    status = record.get("ac3_status_row", {})
    if (
        status.get("verdict") != "green"
        or "crit=C16 probe=c16-receipt-identity verdict=green read_at="
        not in status.get("ledger_row", "")
    ):
        found.append("AC3: the STATUS row is not a green C16 row")
    return found


@pytest.fixture(scope="module")
def record() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(RECORD.read_text())
    return loaded


@pytest.mark.unit
def test_record_holds_all_three_criteria(record: dict[str, Any]) -> None:
    assert record["ticket_id"] == "OMN-26122"
    assert record["probe"] == "c16-receipt-identity"
    assert refusals(record) == []
    assert record["ac2_green_runs"]["newest_run_id"] == 46312937106


@pytest.mark.unit
@pytest.mark.parametrize(
    ("path", "value", "expected"),
    [
        (("ac2_green_runs", "conclusion"), "failure", "AC2"),
        (("ac2_green_runs", "steps"), {"R-DELEG-11": "SKIP"}, "AC2"),
        (("ac2_clause_table", "removed_assertions"), ["R-DELEG-11"], "AC2"),
        (("ac3_status_row", "verdict"), "red", "AC3"),
        (("ac1_cause", "newest_failure_text"), [], "AC1"),
    ],
)
def test_known_bad_records_are_refused(
    record: dict[str, Any], path: tuple[str, ...], value: Any, expected: str
) -> None:
    bad = copy.deepcopy(record)
    node: Any = bad
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    assert any(line.startswith(expected) for line in refusals(bad))
