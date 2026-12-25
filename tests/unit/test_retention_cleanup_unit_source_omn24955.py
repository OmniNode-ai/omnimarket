# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24955: the lab host's retention cleanup unit is a file pass with declared sources.

The unit takes no database (the table pass belongs to the runtime node) and names the settings store as the
source of its archive root.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

TEMPLATE = (
    Path(__file__).parents[2]
    / "scripts/retention/onex-retention-cleanup.service.template"
)


def _lines(prefix: str) -> list[str]:
    return [
        line for line in TEMPLATE.read_text().splitlines() if line.startswith(prefix)
    ]


def test_unit_takes_no_database_from_its_environment() -> None:
    (exec_start,) = _lines("ExecStart=")
    assert "-u OMNIDASH_ANALYTICS_DB_URL " in exec_start
    assert "--db-url" not in exec_start
    assert "docker" not in TEMPLATE.read_text().lower()


def test_unit_names_the_settings_store_as_its_archive_source() -> None:
    header = TEMPLATE.read_text()
    assert "archive_roots.{host}" in header
    assert "write ONEX_RETENTION_ARCHIVE_ROOT" not in header
    assert not _lines("Environment=ONEX_RETENTION_ARCHIVE_ROOT")
