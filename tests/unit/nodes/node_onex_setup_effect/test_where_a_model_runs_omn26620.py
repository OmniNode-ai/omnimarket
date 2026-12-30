# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only a loopback address is "on this computer" (OMN-26620).

Operator 2026-12-04, on Config: a model server at another machine's address was
described as "on this computer".

Failure modes:
  WR1  a server on another machine is said to be on this computer.
  WR2  the other machine is not named.
  WR3  a loopback server stops being "on this computer".
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    selection,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

AWAY = "http://203.0.113.36:8000"


def _served_at(url: str):
    only = model_entry(QWEN, provider="local", url=url)
    return selection().model_copy(
        update={"entries": (only,), "first": ("local", QWEN), "first_url": url}
    )


def _said(the_app) -> str:
    return " ".join(screen_text(the_app).split()).lower()


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("page", ["config", "model"])
async def test_a_server_elsewhere_is_named(page: str, size: tuple[int, int]) -> None:
    """WR1, WR2."""
    the_app = app(chosen=lambda: _served_at(AWAY))
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        # Amended 2026-12-23 (OMN-26620 AC192): on the Providers page too, where the
        # ten providers come first and pgdn opens the Details.
        if size == (80, 24):  # AC65: Details are below
            # Amended 2026-12-06 (OMN-26620 Amendment 23, fixer f12): the Details
            # now start a whole window below (f4, item 2) and the first down past
            # the last model keeps the list in view; pgdn shows the Details whole.
            await pilot.press("pagedown")
            for _ in range(8):
                await pilot.pause()
        said = _said(the_app)
        assert "this computer" not in said, said
        assert "on 203.0.113.36" in said, said


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:8000", "http://localhost:11434", "http://[::1]:8000/v1"],
)
@pytest.mark.parametrize("page", ["config", "model"])
async def test_a_loopback_server_is_on_this_computer(page: str, url: str) -> None:
    """WR3."""
    the_app = app(chosen=lambda: _served_at(url))
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, page)
        # AC73: the Models price reads "$0, this computer".
        words = "$0, this computer" if page == "model" else "on this computer"
        assert words in _said(the_app), _said(the_app)


async def test_two_machines_are_not_called_one() -> None:
    """WR1: one provider with a server here and one elsewhere."""

    def both():
        entries = (
            model_entry(QWEN, provider="local", url="http://127.0.0.1:8000"),
            model_entry("other-model", provider="local", url=AWAY),
        )
        return selection().model_copy(update={"entries": entries})

    the_app = app(chosen=both)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        said = _said(the_app)
        assert "on 2 computers" in said, said
        assert tui_design().words["config_this_computer"] not in said, said
