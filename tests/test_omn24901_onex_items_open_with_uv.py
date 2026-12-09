# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every onex command item of contracts/OMN-24901.yaml opens with ``uv run --frozen onex``.

The local Done gate resolves the first token of a check command; a bare ``onex`` is not an executable there.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-24901.yaml"
PREFIX = ["uv", "run", "--frozen", "onex"]


def _onex_commands() -> list[tuple[str, str]]:
    document: dict[str, Any] = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return [
        (item["id"], check["check_value"])
        for item in document["dod_evidence"]
        for check in item.get("checks", [])
        if "onex " in check.get("check_value", "")
        and check.get("check_type") == "command"
    ]


def _opens_with_uv(command: str) -> bool:
    return shlex.split(command)[: len(PREFIX)] == PREFIX


def test_every_onex_item_opens_with_uv_run_frozen() -> None:
    commands = _onex_commands()
    assert len(commands) == 3
    for item_id, command in commands:
        assert _opens_with_uv(command), f"{item_id}: bare onex command"


def test_check_rejects_a_bare_onex() -> None:
    assert not _opens_with_uv("onex scm pr-view R#1")
    assert _opens_with_uv("uv run --frozen onex scm pr-view R#1")
