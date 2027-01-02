# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 item 22 (AC134): the sign-in screen.

Failure modes this catches: the screen does not say what onex is for, or what
leaves the computer; a line sits at the edge and not in the middle; no keys line;
every failure, whatever its cause, reads "The
sign-in did not finish.", so no connection, a cancel in the browser and a server
error all look the same.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, SignInScreen
from tests.unit.nodes.node_onex_setup_effect.dplus_support import choose
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    _app,
    _Disk,
    _Onex,
    _said,
    disk,
)

__all__ = ["disk"]

pytestmark = pytest.mark.unit

# Amended 2026-12-24 (AC216): the screen asks how to start, and work on this
# computer, which needs no account, comes first.
ABOUT = "onex sends each task to the model that fits it and shows what you saved."
TITLE = "How do you want to start?"
STAYS = "Not signed in. Your work stays here until you add a model or sign in."
KEYS = "↑↓ move · enter choose · ctrl+c quit"


def _lines(app: OnexTui) -> list[str]:
    return [s.text for s in app.screen._compositor.render_strips()]


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_the_screen_asks_how_to_start_in_the_middle(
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
        for words in (ABOUT, TITLE, STAYS, KEYS):
            row = next((line for line in lines if words in line), None)
            assert row, f"{words!r}\n{shown}"
            before, after = row.split(words)
            assert not before.strip() + after.strip(), row
            assert abs(len(before) - len(after)) <= 1, shown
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
    await choose(pilot, app, "sign-in")
    await pilot.pause(0.3)
    await app.workers.wait_for_complete()
    await pilot.pause()


# Amended 2026-12-06 (OMN-26620 Amendment 23, item 5): one name for the service,
# OmniNode, in the onex TUI and the onex CLI.
OFFLINE = (
    "Could not reach OmniNode. Check your connection, then choose “With OmniNode”."
)
CANCELLED = "The sign-in was cancelled. Choose “With OmniNode” to try again."
SERVER = (
    "OmniNode could not sign you in just now. "
    "Wait a minute, then choose “With OmniNode”."
)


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
