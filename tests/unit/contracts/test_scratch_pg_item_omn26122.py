# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The OMN-26122 bus-failure dod item starts its own Postgres and refuses a skip."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

CONTRACT = Path(__file__).resolve().parents[3] / "contracts/OMN-26122.yaml"
ITEM_ID = "dod-omn26122-bus-failure-on-scratch-pg"
TEST_FILE = (
    "tests/nodes/node_gateway_workflow_terminal_effect/"
    "test_delegation_failure_crosses_bus_to_status_read_omn26122.py"
)


def refusals(item: dict[str, Any]) -> list[str]:
    """Name each way the item could read as passed with no database behind it."""
    found: list[str] = []
    if item.get("execution_scope") != "local_done_gate":
        found.append("scope: a hosted run has no initdb, so the item must be local")
    checks = item.get("checks", [])
    if len(checks) != 1 or checks[0].get("check_type") != "command":
        found.append("check: one command check is required")
        return found
    command = str(checks[0].get("check_value", ""))
    for needle, reason in (
        ("initdb", "command: it must start its own throwaway Postgres"),
        ("pg_ctl", "command: it must start its own throwaway Postgres"),
        ("--refuse-skips", "command: a skipped database test must read as failed"),
        (TEST_FILE, "command: it must run the failure-crosses-bus test file"),
        ("INTEGRATION_POSTGRES_PASSWORD=", "command: the tests need the database env"),
        ("stop -m fast", "command: the throwaway database must be stopped"),
    ):
        if needle not in command:
            found.append(reason)
    return found


@pytest.fixture(scope="module")
def item() -> dict[str, Any]:
    contract = yaml.safe_load(CONTRACT.read_text())
    items = [i for i in contract["dod_evidence"] if i["id"] == ITEM_ID]
    assert len(items) == 1
    found: dict[str, Any] = items[0]
    return found


@pytest.mark.unit
def test_item_runs_on_its_own_postgres_and_refuses_a_skip(
    item: dict[str, Any],
) -> None:
    assert refusals(item) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda i: i.pop("execution_scope"), "scope"),
        (
            lambda i: i["checks"][0].update(
                check_value=i["checks"][0]["check_value"].replace("--refuse-skips", "")
            ),
            "skipped",
        ),
        (
            lambda i: i["checks"][0].update(
                check_value=i["checks"][0]["check_value"].replace("initdb", "true")
            ),
            "throwaway",
        ),
        (lambda i: i["checks"][0].update(check_type="test_passes"), "one command"),
    ],
)
def test_known_bad_items_are_refused(
    item: dict[str, Any], mutate: Any, expected: str
) -> None:
    import copy

    bad = copy.deepcopy(item)
    mutate(bad)
    assert any(expected in r for r in refusals(bad))
