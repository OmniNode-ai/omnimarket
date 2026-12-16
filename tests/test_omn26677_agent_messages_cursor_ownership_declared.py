# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agent_messages projection cursor sequence is owned in the manifest (OMN-26677).

omnibase_infra vendors the agent_messages migrations and grants tenant_projection_writer on
public.agent_messages_projection_cursor_seq first; its application SQL gate needs that sequence
to have exactly one correctly typed owner here.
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


def test_agent_messages_cursor_sequence_is_declared_once_as_a_tenant_sequence() -> None:
    with open(MANIFEST) as handle:
        rows: list[dict[str, Any]] = list(
            dict(yaml.safe_load(handle))["database_objects"]
        )
    matches = [r for r in rows if r["name"] == "agent_messages_projection_cursor_seq"]
    assert len(matches) == 1
    row = matches[0]
    assert row["kind"] == "sequence"
    assert row["database_ref"] == "application"
    assert row["schema"] == "public"
    assert row["domain"] == "TENANT"
    assert row["owner_declaration"] == "service:omnimarket_projection_migration_runner"
    assert row["writers"] == []
