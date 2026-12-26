# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The catalog ownership declarations for two workflow state tables (OMN-28444).

The application database domain gate in omnibase_infra resolves every relation a
migration creates against the manifest read here. Migration 121 creates
public.lab_fill_workflow_state, public.function_generation_workflow_state and one
trigger helper for each. Delete any of the four entries and the omnibase_infra
pull request that carries migration 121 fails with "lacks an authoritative
ownership declaration", where nothing here would notice.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

MANIFEST = (
    Path(__file__).resolve().parents[1] / "scripts/application-relation-ownership.yaml"
)
CREATE_MIGRATION = "docker/migrations/forward/121_create_rsd_workflow_state_tables.sql"
AUTHORITY = "service:omnimarket_projection_migration_runner"


def _manifest() -> dict[str, Any]:
    with open(MANIFEST) as handle:
        return dict(yaml.safe_load(handle))


@pytest.mark.parametrize(
    ("table", "role"),
    [
        ("lab_fill_workflow_state", "lab_fill_orchestrator_state"),
        (
            "function_generation_workflow_state",
            "function_generation_orchestrator_state",
        ),
    ],
)
def test_each_table_is_declared_exactly_once_with_its_create_migration(
    table: str, role: str
) -> None:
    rows = [r for r in _manifest()["db_io"]["db_tables"] if r["name"] == table]
    assert len(rows) == 1, f"expected exactly one {table} declaration, got {rows}"
    row = rows[0]
    assert row["schema"] == "public"
    assert row["database_ref"] == "application"
    assert row["migration"] == CREATE_MIGRATION
    assert row["access"] == "read_write"
    assert row["role"] == role


@pytest.mark.parametrize(
    "function",
    [
        "refresh_lab_fill_workflow_state_updated_at",
        "refresh_function_generation_workflow_state_updated_at",
    ],
)
def test_each_trigger_helper_is_declared_exactly_once_as_a_function(
    function: str,
) -> None:
    rows = [r for r in _manifest()["database_objects"] if r["name"] == function]
    assert len(rows) == 1, f"expected exactly one {function} object, got {rows}"
    row = rows[0]
    assert row["kind"] == "function"
    assert row["database_ref"] == "application"
    assert row["schema"] == "public"
    assert row["domain"] == "OMNINODE_INTERNAL"
    assert row["function_signature"] == "()"
    assert row["owner_declaration"] == AUTHORITY
