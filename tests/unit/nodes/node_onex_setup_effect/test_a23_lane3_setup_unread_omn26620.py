# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, items 3 and 6 (AC115, AC118): an unreadable setup is said.

Failure modes:
  S3a  the home strip keeps "1 model ready" after the setup read failed, so a
       damaged settings file still looks healthy (seen: home "1 model ready"
       while /config showed "Your providers 0").
  S3b  the unreadable sentence shows a count, or is missing the next step.
  S6a  Providers shows an empty list, and invites a new key, instead of saying
       the settings file may be damaged.
  S6b  the damaged sentence is shown in a calm colour, not red.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    Backend,
    command,
    offline,
    one,
    replies,
    screen_lines,
    screen_text,
    settle,
    start,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

UNREAD = "Your setup could not be read. Run /doctor."
DAMAGED = (
    "onex could not read its settings file (~/.omninode/delegation/delegation.sqlite). "
    "It may be damaged. Move it aside and run onex setup again; your keys will "
    "need to be added again."
)
TRACE = "sqlite3.DatabaseError: database disk image is malformed"


def _flat(app: OnexTui) -> str:
    return " ".join(screen_text(app).replace("│", " ").split())


class _DamagedBackend(Backend):
    """The CLI as it answers on a damaged settings file: its one sentence, exit 1."""

    async def capture(self, argv: tuple[str, ...], stdin: str | None = None) -> Any:
        if argv[:2] in (("models", "list"), ("models", "connections")):
            self.calls.append(argv)
            return 1, "", DAMAGED + "\n"
        return await super().capture(argv, stdin)

    async def stream(
        self, argv: tuple[str, ...], emit: Any, stdin: str | None = None
    ) -> int:
        code, _out, err = await self.capture(argv, stdin)
        if err:
            emit(err.strip())
        return (
            code if argv[:2] in (("models", "list"), ("models", "connections")) else 0
        )


async def _unreadable() -> ModelTuiStatus:
    raise RuntimeError("models list could not be read")


def _remembered_good_setup() -> None:
    """What the last good read left in the status cache: one model, ready."""
    cli_tui.StatusStore._path.write_text(
        json.dumps(
            {
                "model": QWEN,
                "models": 1,
                "ready_models": 1,
                "runnable_models": 1,
                "delegation": "hook",
                "hooks": {"prompt_hook": "installed"},
            }
        )
    )


def _app(backend: Backend, load_status: Any) -> OnexTui:
    async def load_usage() -> Any:
        return usage()

    return OnexTui(
        root=_root, runner=backend, load_status=load_status, load_usage=load_usage
    )


# Amended 2026-12-24 (OMN-26620 AC217): from 60x24 the big logo stands until the first task, so the
# two-line summary is read one row below that.
@pytest.mark.parametrize("size", [(80, 23), (80, 24), (120, 34), (200, 50)])
async def test_home_says_the_setup_could_not_be_read_and_keeps_no_count(
    size: tuple[int, int],
) -> None:
    """S3a, S3b: wherever the home draws the setup, it is the unread words."""
    _remembered_good_setup()
    the_app = _app(Backend(), _unreadable)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await settle(pilot, 12)
        text = _flat(the_app)
        assert "could not read your setup" in text, text  # the status bar
        assert f"{QWEN} first" not in text, text
        assert "model ready" not in text, text
        assert "models ready" not in text, text
        assert "1 model" not in text, text
        if size == (80, 23):  # the two-line summary shows at this height
            assert UNREAD in text, text


async def test_a_good_read_still_shows_its_count() -> None:
    """The positive control for S3a: the same app with a readable setup."""
    _remembered_good_setup()

    async def good() -> ModelTuiStatus:
        return ModelTuiStatus(
            model=QWEN,
            models=1,
            ready_models=1,
            runnable_models=1,
            delegation="hook",
            hooks={"prompt_hook": "installed"},
        )

    the_app = _app(Backend(), good)
    async with the_app.run_test(size=(80, 23)) as pilot:
        await start(pilot)
        await settle(pilot, 12)
        text = _flat(the_app)
        assert "1 model ready" in text, text
        assert f"{QWEN} first" in text, text
        assert UNREAD not in text
        assert "could not read your setup" not in text


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_providers_page_says_the_settings_file_may_be_damaged(
    size: tuple[int, int],
) -> None:
    """S6a, S6b."""

    async def fine() -> ModelTuiStatus:
        return ModelTuiStatus(model=QWEN, models=1, delegation="off")

    the_app = _app(_DamagedBackend(by_command=replies()), fine)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await settle(pilot, 12)
        text = _flat(the_app)
        assert (
            "Move it aside and run onex setup again; your keys will need to be added again."
            in text
        ), text
        assert "may be damaged" in text
        assert TRACE not in text
        assert "malformed" not in text
        # No empty list inviting a new key.
        assert "Available" not in text, text
        assert "OpenRouter" not in text, text
        panel = one(the_app, "#providers-panel")
        assert panel.has_class("-damaged")
        # The sentence is drawn in the error colour.
        error = Color.parse(str(the_app.current_theme.error))
        lines = screen_lines(the_app)
        row = next(i for i, line in enumerate(lines) if "could not read" in line)
        strip = the_app.screen._compositor.render_strips()[row]
        colours = {
            seg.style.color.get_truecolor()
            for seg in strip
            if seg.text.strip() and seg.style and seg.style.color
        }
        assert (error.r, error.g, error.b) in {tuple(c) for c in colours}, colours
