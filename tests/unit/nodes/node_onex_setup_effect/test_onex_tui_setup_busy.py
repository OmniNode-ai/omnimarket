# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Save while another setup runs says so in plain words (OMN-23413).

Seen 2026-11-13 in the operator's /delegation: a first Save's setup was still
installing Claude Code (a ~200 MB download), and the second Save showed
"was not switched on: RuntimeError: A concurrent setup run holds the setup
lock". Failure modes:
  B1  the lock shows as a Python error, with no word on what to do.
  B2  (control) any other failure still shows its own reason.
"""

from __future__ import annotations

import pytest

from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _selected_rows,
    _SetupFailureRunner,
    _type,
)

pytestmark = pytest.mark.unit

_LOCKED = (
    "Traceback (most recent call last):\n"
    '  File "handler_setup_workflow.py", line 341, in run\n'
    "    ) from None\n"
    "RuntimeError: A concurrent setup run holds the setup lock\n"
)


async def _save_note(errors: str) -> str:
    # AC86 reads both stores successfully before setup can report its own error.
    runner = _SetupFailureRunner(
        [], code=1, errors=errors, by_command=_selected_rows(connection=False)
    )
    app = _app(runner)
    async with app.run_test(size=(140, 44)) as pilot:
        await _type(pilot, "/delegation")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        app.screen.set_all(True)
        await pilot.press("ctrl+s")  # no Save button (OMN-26688)
        for _ in range(6):
            await pilot.pause()
        return " ".join(str(app.screen.query_one("#dnote").render()).split())


async def test_a_save_during_another_setup_says_to_wait() -> None:
    """B1."""
    note = await _save_note(_LOCKED)
    assert "RuntimeError" not in note
    assert "another setup is still running" in note
    assert "save again" in note


async def test_another_failure_keeps_its_own_reason() -> None:
    """B2."""
    note = await _save_note("Error: claude is not logged in\n")
    # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees) (R1-03):
    # the command's own output stays off the page; the plain sentence shows.
    assert "claude is not logged in" not in note
    assert "onex could not turn on the onex plugin in Claude Code." in note, note
    assert "another setup is still running" not in note
