# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""While a sign-in waits, the screen says how to leave and where to open the
link (OMN-26620 AC44).

Failure modes:
  S1  the waiting screen shows the link and the code but not "Esc to cancel",
      so a person who cannot finish has no visible way back.
  S2  over ssh, the browser cannot open on this machine, and nothing says the
      link works on any device.
  S3  the any-device line shows on a local terminal, where it is noise.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    _app,
    _choose,
    _Disk,
    _Onex,
    _said,
    disk,
)

__all__ = ["disk"]
pytestmark = pytest.mark.unit


@pytest.mark.parametrize("remote", [False, True])
async def test_signin_wait_hints(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch, remote: bool
) -> None:
    """S1, S2, S3."""
    for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
        monkeypatch.delenv(name, raising=False)
    if remote:
        monkeypatch.setenv("SSH_CONNECTION", "192.0.2.1 50000 192.0.2.2 22")
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        await _choose(pilot, app, "sign-in")
        said = _said(app)
    assert "Waiting" in said, said
    # Amended 2026-12-06 (operator: key names lowercase in sentences too).
    assert "esc cancel" in said, said
    assert ("any device" in said) is remote, said


async def test_esc_hint_shows_before_the_first_line(disk: _Disk) -> None:
    """S4 (review of walkfix). The sign-in has printed nothing yet (slow
    network): the screen already says Esc to cancel."""
    import asyncio

    class _Quiet(_Onex):
        async def stream(
            self,
            argv: tuple[str, ...],
            emit: Callable[[str], None],
            stdin: str | None = None,
        ) -> int:
            self.calls.append(argv)
            await asyncio.Event().wait()
            return 0

    onex = _Quiet(disk)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        await _choose(pilot, app, "sign-in")
        said = _said(app)
    # Amended 2026-12-06 (operator: key names lowercase in sentences too).
    assert "esc cancel" in said, said
