# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Claude Code sign-in states on /delegation (OMN-27475).

AC1  a locked keychain says in one plain sentence what to do next, and never
     leaves a destructive reshare as the only choice.
AC2  the Claude Code line and plugin list refresh after sign-in with no
     navigation.
AC3  signed-out, sign-in-needed and keychain-locked each show their own line.
"""

from __future__ import annotations

import json

import pytest
from textual.widgets import Static

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _Runner,
    _selected_rows,
    _type,
)

pytestmark = pytest.mark.unit

_VERIFY = ("delegation", "status")


def _verify(claude_code: str | None, status: str = "action_required") -> str:
    evidence = {"claude_code": claude_code} if claude_code else {}
    return json.dumps(
        {
            "observations": [
                {"step": "preflight", "status": "success"},
                {
                    "step": "claude-plugin",
                    "status": status,
                    "fix": "x",
                    "evidence": evidence,
                },
            ]
        }
    )


class _ChangingRunner(_Runner):
    """A fake runner whose delegation status answers from a mutable source."""

    def __init__(self, rows: dict[tuple[str, ...], str]) -> None:
        super().__init__([], by_command=rows)
        self.rows = rows

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        self._by_command = self.rows
        return await super().capture(argv, stdin)


async def _line(runner: _Runner) -> str:
    app = _app(runner)
    async with app.run_test(size=(140, 44)) as pilot:
        await _type(pilot, "/delegation")
        await pilot.press("enter")
        for _ in range(12):
            await pilot.pause()
        return " ".join(str(app.screen.query_one("#claude", Static).render()).split())


async def _line_for(claude_code: str) -> str:
    rows = {**_selected_rows(connection=False), _VERIFY: _verify(claude_code)}
    return await _line(_Runner([], by_command=rows))


async def test_a_locked_keychain_names_the_next_step_and_no_destructive_choice() -> (
    None
):
    """AC1."""
    line = await _line_for("keychain_locked")
    assert "keychain is locked" in line
    assert "Unlock" in line
    lowered = line.lower()
    assert "reshare" not in lowered
    assert "delete" not in lowered
    assert line.count(".") <= 2  # one plain sentence of what to do next


async def test_the_three_sign_in_states_each_show_their_own_line() -> None:
    """AC3."""
    lines = {
        state: await _line_for(state)
        for state in ("signed_out", "sign_in_needed", "keychain_locked")
    }
    assert len(set(lines.values())) == 3
    assert "not signed in" in lines["signed_out"]
    assert "sign in again" in lines["sign_in_needed"]
    assert "keychain" in lines["keychain_locked"]
    assert all("could not be reached" not in line for line in lines.values())


async def test_the_line_refreshes_after_sign_in_without_leaving_the_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC2."""
    monkeypatch.setattr(cli_tui, "_CLAUDE_RECHECK_S", 0.05)
    rows = {**_selected_rows(connection=False), _VERIFY: _verify("signed_out")}
    runner = _ChangingRunner(rows)
    app = _app(runner)
    async with app.run_test(size=(140, 44)) as pilot:
        await _type(pilot, "/delegation")
        await pilot.press("enter")
        for _ in range(12):
            await pilot.pause()
        screen = app.screen
        before = " ".join(str(screen.query_one("#claude", Static).render()).split())
        assert "not signed in" in before
        # Sign-in completes elsewhere: the plugin source now reads ready.
        runner.rows[_VERIFY] = _verify(None, status="success")
        for _ in range(40):
            await pilot.pause(0.05)
            if app.screen is not screen:
                break
        assert app.screen is screen  # no navigation
        after = " ".join(str(screen.query_one("#claude", Static).render()).split())
        assert after != before
        assert "not signed in" not in after


def test_the_setup_check_marks_a_locked_keychain_and_a_redone_sign_in() -> None:
    """The handler's own markers are the ones the tab reads (AC1, AC3)."""
    from omnimarket.nodes.node_onex_setup_effect.handlers import handler_setup_claude

    assert handler_setup_claude._keychain_locked(
        "Couldn't save a login. Keychain is locked. Unlock to login again"
    )
    assert not handler_setup_claude._keychain_locked('{"loggedIn": false}')
    handler = handler_setup_claude.HandlerSetupClaude()
    marks = {
        state: handler._sign_in_observation(state)
        for state in ("signed_out", "sign_in_needed", "keychain_locked")
    }
    assert {m.evidence["claude_code"] for m in marks.values()} == set(marks)
    assert len({m.fix for m in marks.values()}) == 3
    assert "delete" not in (marks["keychain_locked"].fix or "").lower()
