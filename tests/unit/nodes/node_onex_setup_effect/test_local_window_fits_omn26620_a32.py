# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Adding a model server at 80x24, the smallest window onex supports (OMN-26620 AC212).

Failure modes, listed before the code:

W1  the message under the address pushes the window's title, buttons or frame off the screen
W2  the message itself is cut
W3  what gives it room (the example addresses) stays away once the address is changed
W4  the only model of a server has to be marked by hand before it can be saved
W5  a model is marked that the person has taken off, or one of several, or one that the
    person already has
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from textual.pilot import Pilot

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    offline,
    screen_text,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app,
    _enter,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

__all__ = ["offline", "pytestmark"]


def _server(made: Any, backend: Any, answers: dict[str, list[str] | None]) -> None:
    """A model server for each address: the names of its models, or None when it is off."""
    real = backend.capture

    async def capture(
        argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] != ("models", "discover"):
            return await real(argv, stdin)
        models = answers[argv[3]]
        return int(models is None), json.dumps({"models": models or []}), ""

    backend.capture = capture
    made._read_server = lambda _address, _models: {}


async def _asks(pilot: Pilot[int], address: str) -> None:
    field = pilot.app.screen.query_one("#ks-field")
    field.value = address
    await pilot.press("enter")


def _said(made: Any) -> str:
    """The window's own words, without the page behind it."""
    box = made.screen.query_one("#ks-box").region
    rows = screen_text(made).splitlines()[box.y : box.bottom]
    return " ".join(" ".join(row[box.x + 1 : box.right - 1] for row in rows).split())


_OFF, _EMPTY, _ONE, _TWO = (f"http://192.0.2.{n}:8000" for n in range(1, 5))
_SERVERS: dict[str, list[str] | None] = {
    _OFF: None,
    _EMPTY: [],
    _ONE: ["model-one"],
    _TWO: ["model-one", "model-two"],
}


@pytest.mark.parametrize(
    ("address", "says"),
    [
        (_OFF, "Check the address and that the server is running"),
        (_EMPTY, "The server answered, but it lists no models"),
    ],
)
async def test_ac212_the_window_and_its_message_fit_the_smallest_window(
    address: str, says: str
) -> None:
    """W1, W2, W3."""
    made, backend = _app(last=True)
    _server(made, backend, _SERVERS)
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "local")
        assert "http://localhost:11434" in screen_text(made)
        await _asks(pilot, address)
        assert await until(pilot, lambda: says in _said(made)), screen_text(made)
        assert "Nothing was saved." in _said(made)
        rows = screen_text(made).splitlines()
        window = made.screen.query_one("#ks-box").region
        assert window.bottom < made.size.height, "it covers the line of keys"
        assert "Add Local Provider" in rows[window.y]
        assert "╰" in rows[window.bottom - 1]
        await pilot.press("x")
        await settle(pilot)
        assert "http://localhost:11434" in screen_text(made)


@pytest.mark.parametrize(
    ("address", "ticked"), [(_ONE, ["model-one"]), (_TWO, [])], ids=["one", "two"]
)
async def test_ac212_the_only_model_of_a_server_is_already_marked(
    address: str, ticked: list[str]
) -> None:
    """W4, W5."""
    made, backend = _app(last=True)
    _server(made, backend, _SERVERS)
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "local")
        await _asks(pilot, address)
        assert await until(pilot, lambda: "model-one" in screen_text(made), 20)
        await settle(pilot)
        table = made.screen.query_one("#found")
        assert [entry.model_id for entry in table.ticked] == ticked
        before = len(ticked)
        await pilot.press("space")
        await settle(pilot)
        assert len(table.ticked) == (before + 1) % 2
