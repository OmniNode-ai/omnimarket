# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 item 23 (AC135): one command per page, one wording.

Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): item 23
named the pages /providers and /models with /config and /model as aliases; the
operator ruled "/config only everywhere" and "/model only", so /config opens the
Providers page, /model opens the Models page, and the other two names are gone.

Failure modes this catches: the / menu leads with other names than /config and
/model; /config or /model stops opening its page; messages send people to a place
by different phrasings ("Run /config", "the Providers tab", "Open Providers",
"Check Models") or by a command that no longer exists; "/models add" typed in the
onex TUI runs the onex CLI's own command.
"""

from __future__ import annotations

import re

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    start,
)


async def test_the_menu_lists_config_and_model_first() -> None:
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu leads with /config and /model, and never lists /providers or /models.
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await pilot.press("slash")
        options = the_app.screen.query_one("#palette").options
        listed = [
            next(w for w in str(o.prompt).split() if w.startswith("/")) for o in options
        ]
        assert listed[:2] == ["/config", "/model"], listed
        assert "/providers" not in listed, listed
        assert "/models" not in listed, listed


@pytest.mark.parametrize(
    ("typed", "screen"),
    [
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): /providers and /models no longer open a page; test_a23_f20_config_model_only_omn26620.py checks they are refused.
        ("config", "ProvidersScreen"),
        ("model", "ModelPickScreen"),
    ],
)
async def test_each_name_opens_its_page(typed: str, screen: str) -> None:
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, typed)
        assert type(the_app.screen).__name__ == screen, type(the_app.screen)


async def test_models_add_typed_runs_no_cli_command() -> None:
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        before = list(backend.calls)
        await command(pilot, "models add openai")
        ran = [c for c in backend.calls[len(before) :] if c[:2] == ("models", "add")]
        assert ran == [], ran


# Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the place is named by /config and /model; /providers and /models are the old names now.
_OLD_PLACES = re.compile(
    r"Run /config|Providers tab|Models tab|Open Providers|Check Models"
    r"|/providers\b|/models\b"
)


def test_every_message_names_a_place_one_way() -> None:
    design = tui_design()
    words = dict(design.words)
    words["delegation.no_models"] = design.delegation.no_models
    words["delegation.table_title"] = design.delegation.table_title
    old = {k: v for k, v in words.items() if _OLD_PLACES.search(str(v))}
    assert old == {}, old
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the home and status lines point at /config.
    assert "/config" in words["home_no_runnable"]
    assert "/config" in words["status_none"]
