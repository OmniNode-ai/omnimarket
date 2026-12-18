# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agent message table, board view and cursor sequence, owned in this manifest (OMN-26677).

omnibase_infra vendors node_projection_agent_message's two migrations before this repo ships them,
and its application SQL gate needs every object they create or grant to have exactly one correctly
typed owner here: the agent_messages table (a typed db_io declaration), the agent_message_board view
and the agent_messages_projection_cursor_seq sequence the BIGSERIAL column creates. Failure modes: an
object is missing, declared twice, declared as the wrong kind, or declared under another schema,
domain or owner than the projection migration runner.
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
CREATE_MIGRATION = "src/omnimarket/nodes/node_projection_agent_message/migrations/0000_create_agent_messages.sql"


def _manifest() -> dict[str, Any]:
    with open(MANIFEST) as handle:
        return dict(yaml.safe_load(handle))


def _declarations(name: str) -> list[dict[str, Any]]:
    data = _manifest()
    rows = [
        row
        for section in ("database_objects", "relation_evidence")
        for row in data[section]
        if row["name"] == name
    ]
    rows += [row for row in data["db_io"]["db_tables"] if row["name"] == name]
    return rows


def test_agent_messages_table_has_one_typed_db_io_declaration() -> None:
    rows = [
        row
        for row in _manifest()["db_io"]["db_tables"]
        if row["name"] == "agent_messages"
    ]
    assert len(rows) == 1, rows
    (row,) = rows
    assert row["database_ref"] == "application"
    assert row["schema"] == "public"
    assert row["migration"] == CREATE_MIGRATION
    assert row["access"] == "read_write"


def test_agent_message_board_view_is_declared_once_as_a_view() -> None:
    rows = _declarations("agent_message_board")
    assert len(rows) == 1, rows
    (row,) = rows
    assert row["kind"] == "view"
    assert row["database_ref"] == "application"
    assert row["schema"] == "public"
    assert row["owner_declaration"] == RUNNER
    assert row["producer"] == CREATE_MIGRATION
    assert row["authoritative_sources"] == [CREATE_MIGRATION]
    assert row["writers"] == []


def test_cursor_sequence_is_declared_once_as_a_sequence() -> None:
    rows = _declarations("agent_messages_projection_cursor_seq")
    assert len(rows) == 1, rows
    (row,) = rows
    assert row["kind"] == "sequence"
    assert row["database_ref"] == "application"
    assert row["schema"] == "public"
    assert row["owner_declaration"] == RUNNER
    assert row["writers"] == []
