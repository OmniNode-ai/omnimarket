# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 item 22 (AC134): the sign-in screen.

Failure modes this catches: the screen never says a browser opens or that a
person with no account can make one; the line asking to sign in sits outside the
box at column 0; no keys line; every failure, whatever its cause, reads "The
sign-in did not finish.", so no connection, a cancel in the browser and a server
error all look the same.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, SignInScreen
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    _app,
    _Disk,
    _Onex,
    _said,
    disk,
)

__all__ = ["disk"]

pytestmark = pytest.mark.unit

# OMN-27629 (ruling 2026-12-15): sign-in is for the cloud; local work needs none.
ASK = "Sign in to use the OmniNode cloud and your dashboard."
NO_ACCOUNT = "Just working on this computer? You don't need an account."
KEYS = "↑↓ move · enter choose · ctrl+c quit"


def _lines(app: OnexTui) -> list[str]:
    return [s.text for s in app.screen._compositor.render_strips()]


def _column(lines: list[str], words: str) -> int:
    row = next(line for line in lines if words in line)
    return row.index(words)


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_the_screen_says_a_browser_opens_and_offers_an_account(
    disk: _Disk,
    size: tuple[int, int],
) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=size) as pilot:
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignInScreen)
        lines = _lines(app)
        shown = "\n".join(lines)
        for words in (
            "Welcome to onex",
            # The rest of the sentence wraps inside the box at 80 columns.
            "onex sends your coding work to the model that fits it",
            ASK,
            NO_ACCOUNT,
            KEYS,
        ):
            assert any(words in line for line in lines), f"{words!r}\n{shown}"
        # Under the box, indented to its text: nothing at column 0.
        inside = _column(lines, "Welcome to onex")
        assert inside > 0
        assert _column(lines, ASK) == inside, shown
        assert _column(lines, NO_ACCOUNT) == inside, shown
        assert _column(lines, KEYS) == inside, shown
        assert "OmniNode sends" not in shown


def _failing(disk: _Disk, said: str) -> _Onex:
    onex = _Onex(disk, code=1, stores=None)
    real = onex.stream

    async def stream(
        argv: tuple[str, ...], emit: Callable[[str], None], stdin: str | None = None
    ) -> int:
        code = await real(argv, emit, stdin)
        emit(said)
        return code

    vars(onex)["stream"] = stream
    return onex


async def _choose_sign_in(pilot: Pilot[int], app: OnexTui) -> None:
    await pilot.press("enter")
    await pilot.pause(0.3)
    await app.workers.wait_for_complete()
    await pilot.pause()


# Amended 2026-12-06 (OMN-26620 Amendment 23, item 5): one name for the service,
# OmniNode, in the onex TUI and the onex CLI.
OFFLINE = "Could not reach OmniNode. Check your connection, then choose Sign in."
CANCELLED = "The sign-in was cancelled. Choose Sign in to try again."
SERVER = "OmniNode could not sign you in just now. Wait a minute, then choose Sign in."


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "Error: sign-in failed: cannot reach the sign-in server for dev "
            "(https://dev.auth.omninode.ai/realms/omninode): ConnectError.",
            OFFLINE,
        ),
        (
            "Error: sign-in failed: the sign-in was cancelled in the browser "
            "(access_denied); nothing was stored.",
            CANCELLED,
        ),
        ("Error: sign-in cancelled; nothing was stored.", CANCELLED),
        (
            "Error: sign-in failed: the sign-in server for dev answered HTTP 503 at "
            "https://dev.auth.omninode.ai/realms/omninode/.well-known/x.",
            SERVER,
        ),
    ],
)
async def test_each_failure_says_its_own_cause_every_time(
    disk: _Disk,
    raw: str,
    expected: str,
) -> None:
    app = _app(_failing(disk, raw))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.3)
        for _ in range(2):  # the second failure still names its cause
            await _choose_sign_in(pilot, app)
            said = _said(app)
            assert expected in said, said
            assert "did not finish" not in said, said
            assert "ConnectError" not in said, said
            assert "HTTP 503" not in said, said
