# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The required-contexts cursor sequence, owned in this manifest (OMN-28369).

omnibase_infra grants omninode_runtime USAGE on this sequence by name, and its application SQL gate
needs every object it grants to have exactly one correctly typed owner here. Failure modes: the
sequence is missing, declared twice, or declared as another kind, schema, domain or owner.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

MANIFEST = (
    Path(__file__).resolve().parents[1] / "scripts/application-relation-ownership.yaml"
)
SEQUENCE = "required_contexts_projection_cursor_seq"


def test_required_contexts_cursor_sequence_has_one_typed_owner() -> None:
    data = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    rows = [
        row
        for section in ("database_objects", "relation_evidence")
        for row in data[section]
        if row["name"] == SEQUENCE
    ]
    assert len(rows) == 1, rows
    (row,) = rows
    assert row["kind"] == "sequence"
    assert row["database_ref"] == "application"
    assert row["schema"] == "omninode_internal"
    assert row["domain"] == "OMNINODE_INTERNAL"
    assert row["owner_declaration"] == "service:omnimarket_projection_migration_runner"
    assert row["writers"] == []
