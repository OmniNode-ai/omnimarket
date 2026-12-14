# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A contract command that imports omnimarket runs under ``uv run``, as every sibling item does.

The Done gate runs a ``command`` check with the interpreter on its PATH. A bare ``python3 -m
omnimarket...`` finds no omnimarket there (ModuleNotFoundError), so the live seven-day count item
failed the gate while its twenty-one siblings, all under ``uv run``, passed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26656.yaml"
LIVE_ID = "dod-omn26656-seven-day-count-live"
OWN_ID = "dod-omn26656-live-count-runs-under-uv"


def _commands() -> list[tuple[str, str]]:
    document: dict[str, Any] = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return [
        (item["id"], check["check_value"])
        for item in document["dod_evidence"]
        for check in item.get("checks", [])
        if check.get("check_type") == "command"
    ]


def _imports_omnimarket(command: str) -> bool:
    return "-m omnimarket" in command


def test_the_live_count_command_runs_under_uv() -> None:
    live = [command for item_id, command in _commands() if item_id == LIVE_ID]
    assert len(live) == 1
    assert live[0].startswith("uv run "), live[0]


def test_no_omnimarket_module_command_is_bare_python() -> None:
    bare = [
        item_id
        for item_id, command in _commands()
        if _imports_omnimarket(command) and not command.startswith("uv run ")
    ]
    assert bare == []


def test_the_item_for_this_fix_binds_a_criterion() -> None:
    """The hosted base control reads only bound checks: an item binding no criterion leaves it
    with zero bound checks and the Repo Evidence Gate refuses the change."""
    document: dict[str, Any] = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    own = [i for i in document["dod_evidence"] if i["id"] == OWN_ID]
    assert len(own) == 1
    assert own[0].get("binds_ac"), own[0]


def test_check_rejects_a_bare_python_module_command() -> None:
    bad = "python3 -m omnimarket.nodes.x"
    assert _imports_omnimarket(bad)
    assert not bad.startswith("uv run ")
