# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The catalog ownership declaration for skill_execution_snapshots (OMN-28335).

The application database domain gate in omnibase_infra resolves every relation a
changed migration alters against the manifest read here. The vendored migration
that adds applied_records alters public.skill_execution_snapshots; delete the
entry and the omnibase_infra pull request fails, where nothing here would notice.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

MANIFEST = (
    Path(__file__).resolve().parents[1] / "scripts/application-relation-ownership.yaml"
)
CREATE_MIGRATION = (
    "src/omnimarket/nodes/node_projection_skill_executions/migrations/"
    "0001_create_skill_execution_snapshots.sql"
)


def test_the_table_is_declared_exactly_once_with_its_create_migration() -> None:
    manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    rows = [
        r
        for r in manifest["db_io"]["db_tables"]
        if r["name"] == "skill_execution_snapshots"
    ]
    assert len(rows) == 1, f"expected exactly one declaration, got {rows}"
    row = rows[0]
    assert row["schema"] == "public"
    assert row["database_ref"] == "application"
    assert row["migration"] == CREATE_MIGRATION
    assert row["access"] == "write"
    assert row["role"] == "skill_executions_aggregate"
