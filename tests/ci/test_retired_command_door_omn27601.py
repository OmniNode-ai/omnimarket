# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway command door and its poller are retired (OMN-27601 AC4)."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
RETIRED = "node_gateway_command_door_effect"


def test_no_source_file_names_the_retired_command_door() -> None:
    naming = [
        str(path.relative_to(REPO_ROOT))
        for path in (REPO_ROOT / "src").rglob("*")
        if path.is_file()
        and "__pycache__" not in path.parts
        and RETIRED.encode() in path.read_bytes()
    ]
    assert naming == []


def test_the_retired_command_door_has_no_entry_point() -> None:
    assert RETIRED not in (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
