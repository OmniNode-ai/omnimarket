# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The catalog ownership declarations for the work state panel state (OMN-24528).

The application database domain gate in omnibase_infra resolves every relation a
migration creates against the manifest read here. Migration 118 creates
public.work_state_panel_state and its trigger helper; delete either entry and the
omnibase_infra pull request that carries migration 118 fails with "lacks an
authoritative ownership declaration", on another repository's pull request,
where nothing here would notice. That is what this test is for.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)
from tests.unit.nodes.node_dod_verify.omn_20858_ticket_reader import criteria_body

pytestmark = pytest.mark.unit

MANIFEST = (
    Path(__file__).resolve().parents[1] / "scripts/application-relation-ownership.yaml"
)
CREATE_MIGRATION = "docker/migrations/forward/118_create_work_state_panel_state.sql"
TABLE = "work_state_panel_state"
FUNCTION = "refresh_work_state_panel_state_updated_at"
AUTHORITY = "service:omnimarket_projection_migration_runner"


def _manifest() -> dict[str, Any]:
    with open(MANIFEST) as handle:
        return dict(yaml.safe_load(handle))


def test_the_table_is_declared_exactly_once_with_its_create_migration() -> None:
    rows = [r for r in _manifest()["db_io"]["db_tables"] if r["name"] == TABLE]
    assert len(rows) == 1, f"expected exactly one {TABLE} declaration, got {rows}"
    row = rows[0]
    assert row["schema"] == "public"
    assert row["database_ref"] == "application"
    assert row["migration"] == CREATE_MIGRATION
    assert row["access"] == "read_write"
    assert row["role"] == "work_state_panel_reducer_state"


def test_the_trigger_helper_is_declared_exactly_once_as_a_function() -> None:
    rows = [r for r in _manifest()["database_objects"] if r["name"] == FUNCTION]
    assert len(rows) == 1, f"expected exactly one {FUNCTION} object, got {rows}"
    row = rows[0]
    assert row["kind"] == "function"
    assert row["schema"] == "public"
    assert row["function_signature"] == "()"
    assert row["owner_declaration"] == AUTHORITY


CONTRACT = Path(__file__).resolve().parents[1] / "contracts/OMN-24528.yaml"
MIGRATION_CHANGE = "OmniNode-ai/omnibase_infra#5998"
LIVE_CRITERIA = {
    "AC1": "AC1: forward migration 117 creates work_state_panel_state keyed on projector -- falsifier: pytest tests/unit/db/test_migration_117_work_state_panel_state_omn19998.py -q",
    "AC2": "AC2: the runtime role is granted work_state_panel_state in every shipped profile -- falsifier: python scripts/generate_application_database_table_grants.py --check",
    "AC3": "AC3: integrated: the table exists on the running lab database with the migration's columns -- falsifier: select the column names of work_state_panel_state on the lab database",
}


def _contract() -> dict[str, Any]:
    return dict(yaml.safe_load(CONTRACT.read_text(encoding="utf-8")))


def test_the_live_ticket_criterion_this_change_does_not_deliver_is_pinned_by_name() -> (
    None
):
    """AC3 was added to the ticket; the migration change delivers it, so a pin item names that change."""
    contract = _contract()
    items = [i for i in contract["dod_evidence"] if "AC3" in i.get("binds_ac", [])]
    assert len(items) == 1, items
    assert MIGRATION_CHANGE in items[0]["description"]
    # The pinned change creates the table through CREATE_MIGRATION, so the manifest of
    # this repository must name that migration as the table's creator.
    created = [r for r in _manifest()["db_io"]["db_tables"] if r["name"] == TABLE]
    assert [r["migration"] for r in created] == [CREATE_MIGRATION]
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-24528", criteria_body(LIVE_CRITERIA))
    assert not [d.summary() for d in drift if d.label == "AC3"]
