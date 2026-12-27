# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/metering is not a page of its own (OMN-26620 AC48); it prints the numbers (AC206,
test_pages_without_numbers_omn26620_a31.py).

Failure modes:
  M1  the / menu or the palette lists /metering.
  M4  a hint or message sends a person to /metering as a page, or the help of
      `onex metering` still sends them to a panel that is gone.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.cli.cli_metering import metering_command
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    offline,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_DESIGN = Path(cli_tui.__file__).with_name("tui_design.yaml")


async def test_menu_has_no_metering() -> None:
    """M1."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        listed = [" ".join(entry.path) for entry in the_app._matches("")]
        assert "dashboard" in listed
        assert "metering" not in listed
        assert the_app._matches("meter") == []
        titles = [c.title for c in the_app.get_system_commands(the_app.screen)]
        assert "/dashboard" in titles
        assert "/metering" not in titles


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def test_only_the_commands_own_help_names_metering() -> None:
    """M4."""
    design = yaml.safe_load(_DESIGN.read_text(encoding="utf-8"))
    assert [s for s in _strings(design) if "/metering" in s] == []
    node = _DESIGN.parent
    for source in node.rglob("*.py"):
        assert "Run /metering" not in source.read_text(encoding="utf-8"), source.name
    helped = CliRunner().invoke(metering_command, ["--help"]).output
    said = " ".join(helped.split())
    assert "In the onex TUI, /metering prints the same figures." in said
    assert "Usage panel" not in said
