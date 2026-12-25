# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every lab-work item of contracts/OMN-26720.yaml opens with ``uv run --frozen`` and names the workspace root.

The local Done gate resolves the first token of a check command; a bare ``onex`` is not an executable there, and
``onex lab-work run`` cannot read the lab bus lane declaration without ``--omnibase-path``.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26720.yaml"
PREFIX = ["uv", "run", "--frozen", "onex", "lab-work", "run"]


def _lab_work_commands() -> list[tuple[str, str]]:
    document: dict[str, Any] = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return [
        (item["id"], check["check_value"])
        for item in document["dod_evidence"]
        for check in item.get("checks", [])
        if "lab-work run" in check.get("check_value", "")
    ]


def _opens_with_uv(command: str) -> bool:
    return shlex.split(command)[: len(PREFIX)] == PREFIX


def _names_root(command: str) -> bool:
    words = shlex.split(command)
    outer = words[: words.index("--")] if "--" in words else words
    return "--omnibase-path" in outer


def test_every_lab_work_item_opens_with_uv_and_names_the_root() -> None:
    commands = _lab_work_commands()
    assert commands
    for item_id, command in commands:
        assert _opens_with_uv(command), (
            f"{item_id}: does not open with uv run --frozen onex"
        )
        assert _names_root(command), f"{item_id}: names no --omnibase-path"


def test_check_rejects_a_bare_onex_and_a_missing_root() -> None:
    bad = "onex lab-work run --bus-lane dev --repo R -- uv run pytest x"
    good = 'uv run --frozen onex lab-work run --bus-lane dev --omnibase-path "/w" --repo R -- uv run pytest x'
    assert not _opens_with_uv(bad)
    assert not _names_root(bad)
    assert _opens_with_uv(good)
    assert _names_root(good)
