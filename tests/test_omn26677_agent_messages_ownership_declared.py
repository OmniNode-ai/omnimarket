# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agent_messages table, its board view and cursor sequence are owned in this manifest (OMN-26677).

omnibase_infra vendors the agent_messages migration before this repo ships it, and its application SQL
gate needs every object that migration creates to have exactly one owner here. Failure modes: an object
is missing, declared twice, or declared as the wrong kind, schema or owner.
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
RUNNER = "service:omnimarket_projection_migration_runner"


def _only(name: str, kind: str, section: str) -> dict[str, Any]:
    with open(MANIFEST) as handle:
        doc = dict(yaml.safe_load(handle))
    everywhere = [
        row
        for key in ("database_objects", "relation_evidence")
        for row in doc[key]
        if row["name"] == name
    ]
    assert len(everywhere) == 1, f"expected one {name} declaration, got {everywhere}"
    row = everywhere[0]
    assert row in doc[section]
    assert row["kind"] == kind
    assert row["database_ref"] == "application"
    assert row["schema"] == "public"
    assert row["owner_declaration"] == RUNNER
    return dict(row)


def test_agent_messages_table_is_declared_once() -> None:
    assert _only("agent_messages", "table", "relation_evidence")["domain"]


def test_agent_message_board_view_is_declared_once() -> None:
    _only("agent_message_board", "view", "relation_evidence")


def test_agent_messages_cursor_sequence_is_declared_once() -> None:
    row = _only("agent_messages_projection_cursor_seq", "sequence", "database_objects")
    assert row["writers"] == []
