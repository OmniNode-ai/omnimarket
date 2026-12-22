# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A settings write goes to the store and never rewrites a tracked overlay file (OMN-27741).

The write-back used to ``yaml.safe_dump`` the whole overlay file under ``ONEX_SKILL_OVERLAY_ROOTS`` with a provenance line,
which dropped every comment and left a canonical clone dirty so clone sync could not move it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.handlers.overlay_store.store_in_memory import (
    InMemoryOverlayStore,
)
from omnimarket.handlers.settings import settings_cli
from omnimarket.handlers.settings.settings_cli import settings_group

pytestmark = pytest.mark.unit

TRACKED = (
    "# a comment the old write-back dropped\nschema_version: 1\nresponders: [old]\n"
)


def test_settings_set_leaves_tracked_overlay_file_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "roots" / "delegation_check_responders"
    home.mkdir(parents=True)
    tracked = home / "overlay.yaml"
    tracked.write_bytes(TRACKED.encode())
    before = tracked.read_bytes()
    monkeypatch.setattr(settings_cli, "_set_main", lambda _argv: 0)
    store = InMemoryOverlayStore()
    asyncio.run(
        store.write_version(
            {
                "overlay_id": "delegation_check_responders",
                "digest": "d1",
                "revision": 3,
                "loaded_at": "2026-12-17T00:00:00+00:00",
                "document": {"schema_version": 1, "responders": ["a"]},
            }
        )
    )
    result = CliRunner().invoke(
        settings_group,
        [
            "set",
            "delegation_check_responders",
            "responders",
            '["new"]',
            "--actor",
            "lane-7",
        ],
        obj={"table": store},
        env={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")},
    )
    assert result.exit_code == 0, result.output
    assert tracked.read_bytes() == before
    assert [p.name for p in home.iterdir()] == ["overlay.yaml"]
    assert "no overlay file was rewritten" in result.output
