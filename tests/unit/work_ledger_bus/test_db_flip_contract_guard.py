# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19609: the database-only write path opens its connection at one marked boundary.

The Imperative Contract Guard (omnibase_core) flags a direct ``asyncpg.connect`` in a freestanding
``src/`` module. The repo's own precedent for a DSN-injected boundary is one call carrying an inline
``# no-contract-check: <reason>`` comment (``projection/postgres_read_database.py``). The guard itself
runs in CI; this test holds the same rule locally: every direct connect in ``db_flip.py`` is on a
marked line, and there is one such line.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SOURCE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_work_ledger_append_effect/adapters/database_flip.py"
)
_MARK = re.compile(r"#\s*no-contract-check:\s*\S")


def unmarked_connects(source: str) -> list[int]:
    """1-based lines of a direct ``asyncpg.connect`` call with no inline marker."""
    return [
        n
        for n, line in enumerate(source.splitlines(), start=1)
        if "asyncpg.connect(" in line
        and not line.lstrip().startswith("#")
        and not _MARK.search(line)
    ]


def test_control_unmarked_connect_is_found() -> None:
    assert unmarked_connects("conn = await asyncpg.connect(dsn)\n") == [1]
    marked = "conn = await asyncpg.connect(dsn)  # no-contract-check: DSN-injected\n"
    assert unmarked_connects(marked) == []


def test_db_flip_has_no_unmarked_direct_connect() -> None:
    assert unmarked_connects(SOURCE.read_text(encoding="utf-8")) == []


def test_db_flip_opens_connections_at_one_boundary() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    assert text.count("asyncpg.connect(") == 1
