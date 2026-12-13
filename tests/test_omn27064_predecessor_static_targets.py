# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27064: predecessor migrations name their relations as literals; the table is owned."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
NODES = ROOT / "src" / "omnimarket" / "nodes"
PREDECESSORS = (
    NODES
    / "node_projection_delegation"
    / "migrations"
    / "0009b_drop_stale_delegation_dashboard_views.sql",
    NODES
    / "node_projection_delegation_inference_response"
    / "migrations"
    / "0000z_keep_tenant_rekeyed_shape_before_0001.sql",
)
MANIFEST = ROOT / "scripts" / "application-relation-ownership.yaml"


@pytest.mark.unit
@pytest.mark.parametrize("path", PREDECESSORS, ids=lambda p: p.name)
def test_predecessor_builds_no_relation_name_at_run_time(path: Path) -> None:
    code = "\n".join(
        line
        for line in path.read_text().splitlines()
        if not line.lstrip().startswith("--")
    )
    for forbidden in ("format(", "v_table", "v_check", "v_view"):
        assert forbidden not in code


@pytest.mark.unit
def test_inference_response_table_has_one_ownership_declaration() -> None:
    manifest = yaml.safe_load(MANIFEST.read_text())
    name = "projection_delegation_inference_response_text"
    relations = [r for r in manifest["relation_evidence"] if r["name"] == name]
    tables = [t for t in manifest["db_io"]["db_tables"] if t["name"] == name]
    assert len(relations) == 1
    assert len(tables) == 1
