# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 30 (AC142): the 0.0.3 notes say what onex shows.

Failure modes:
  W30a  the notes still say a sidebar, when the pages are tabs across the top.
  W30b  the notes name [[key:shift+tab]] but onex lists no such key, so the docs
        page would show a key onex does not have.
  W30c  the OpenRouter change is not in the notes.
  W30d  the website export (onex_docs.json) is not regenerated from the notes.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_docs_export import DOCS_EXPORT
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

pytestmark = pytest.mark.unit

TABS = (
    "Five tabs across the top: Providers, Models, Delegation, Dashboard and "
    "Docker. [[key:tab]] and [[key:shift+tab]] move between them."
)
OPENROUTER = (
    "OpenRouter models show OpenRouter's own names over their full ids, and its "
    "routers, such as the Free Models Router, now work."
)


def _changes(version: str = "0.0.3") -> list[str]:
    return list(next(e for e in tui_design().changelog if e.version == version).changes)


def test_the_notes_say_tabs_not_a_sidebar() -> None:
    """W30a."""
    changes = _changes()
    assert TABS in changes, changes
    assert not any("sidebar" in line.lower() for line in changes), changes


def test_shift_tab_is_a_key_onex_lists() -> None:
    """W30b."""
    design = tui_design()
    keys = {k for group in (*design.keys, design.picker_keys) for k, _ in group.rows}
    assert "shift+tab" in keys, sorted(keys)


def test_the_openrouter_change_is_in_the_notes() -> None:
    """W30c."""
    assert OPENROUTER in _changes()


def test_the_website_export_carries_the_new_notes() -> None:
    """W30d."""
    committed = json.loads(DOCS_EXPORT.read_text(encoding="utf-8"))
    entry = next(e for e in committed["changelog"] if e["version"] == "0.0.3")
    assert TABS in entry["changes"], entry
    assert OPENROUTER in entry["changes"], entry
    assert not any("sidebar" in c.lower() for c in entry["changes"]), entry
