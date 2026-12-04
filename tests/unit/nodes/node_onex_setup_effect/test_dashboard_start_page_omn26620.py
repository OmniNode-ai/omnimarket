# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC36 and AC37 (OMN-26620) on the TUI Dashboard page.

Failure modes:
  DP1  nothing says the local data is being updated while a start waits.
  DP2  the line stays after the update is over.
  DP3  a failed start does not show what it tripped on.
  DP4  a failure that carries a raw cause reaches the screen.
"""

from __future__ import annotations

import asyncio

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    one,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

UPDATING = "Updating your local data (first start after an update)…"
REASON = (
    "The dashboard could not open its local port. Close what is using it, then "
    "start it again. Details: ~/.onex/logs/dashboard.log"
)


class _Refusing(Backend):
    """`dashboard start` fails with ``said`` as its last line."""

    def __init__(self, said: str) -> None:
        super().__init__()
        self.said = said
        self._by_command[("dashboard", "status")] = '{"status": "unavailable"}'

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("dashboard", "start"):
            return 1, "", f"{UPDATING}\nError: {self.said}\n"
        return await super().capture(argv, stdin)


def _note(the_app: cli_tui.OnexTui) -> str:
    return " ".join(text_in(the_app, one(the_app, "#bnote")).split())


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_page_says_it_is_updating_while_it_is(
    size: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """DP1, DP2."""
    updating = [True]
    monkeypatch.setattr(
        cli_tui, "dashboard_updating", lambda _home: updating[0], raising=False
    )
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await asyncio.sleep(0.8)
        await settle(pilot)
        said = _note(the_app)
        assert "Updating your local data" in said, said
        assert "after an update" in said, said
        updating[0] = False
        await asyncio.sleep(0.8)
        await settle(pilot)
        assert "Updating" not in _note(the_app), _note(the_app)


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_a_failed_start_shows_its_reason(size: tuple[int, int]) -> None:
    """DP3."""
    the_app = app(_Refusing(REASON))
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await pilot.press("s")
        await settle(pilot, 20)
        said = _note(the_app)
        assert "could not open its local port" in said, said
        assert "dashboard.log" in said.replace(" ", ""), said


async def test_a_raw_failure_is_not_shown() -> None:
    """DP4."""
    the_app = app(_Refusing("[Errno 98] /nowhere/x.sqlite is locked"))
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await pilot.press("s")
        await settle(pilot, 20)
        said = _note(the_app)
        assert said, "the failure is not said at all"
        for raw in ("Errno", "/nowhere", "sqlite"):
            assert raw not in said, said
