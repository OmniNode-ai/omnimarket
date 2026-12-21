# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26623: Postgres does not order the terms of an AND, so the weekly view
must take the length of attempt_history only inside a CASE that has already
checked it is an array. Reads the last migration that defines the view.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "src/omnimarket/nodes/node_projection_delegation/migrations"
)
_DEFINES_VIEW = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+public\.projection_delegation_quality_weekly\b",
    re.IGNORECASE,
)
_GUARDED = re.compile(
    r"CASE\s+WHEN\s+jsonb_typeof\(attempt_history\)\s*=\s*'array'\s+"
    r"THEN\s+jsonb_array_length\(attempt_history\)",
    re.IGNORECASE,
)


def _sql_of_the_last_definition() -> str:
    definitions = [
        path
        for path in sorted(_MIGRATIONS.glob("*.sql"))
        if _DEFINES_VIEW.search(path.read_text(encoding="utf-8"))
    ]
    assert definitions, "no migration defines the weekly view"
    lines = definitions[-1].read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("--"))


def test_every_array_length_in_the_weekly_view_is_inside_its_type_guard() -> None:
    sql = _sql_of_the_last_definition()
    lengths = len(re.findall(r"jsonb_array_length\(", sql, re.IGNORECASE))
    assert lengths > 0
    assert len(_GUARDED.findall(sql)) == lengths
