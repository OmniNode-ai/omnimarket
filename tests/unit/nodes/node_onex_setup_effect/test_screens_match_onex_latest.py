# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A finished task, a failed task and /config are the screens onex-latest draws,
cell for cell: words, colours and backgrounds (OMN-26688). Falsifiers for the
proposed rewording of OMN-26620 AC3, AC10 and AC14; not yet bound.

The files under ``fixtures/screens_onex_latest`` were recorded from the
onex-latest build's source by the functions below. This test never writes them.

Failure modes:
  P1  a finished task is drawn another way: a state bar, one facts line, a fact
      missing or in another colour (AC3).
  P2  a failed task gets a card, or another reason line (AC3, AC10).
  P3  a background is painted where onex-latest paints none, or another colour
      is used (AC10).
  P4  /config lists other providers, in another order, opens on another tab or
      searches differently (AC14).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from rich.text import Text
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Input

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect import (
    test_config_providers_table as config,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner, _type
from tests.unit.nodes.node_onex_setup_effect.test_start_screen_matches_onex_latest import (
    _cells,
    _text,
)

pytestmark = pytest.mark.unit

GOLDEN = Path(__file__).parent / "fixtures" / "screens_onex_latest"
SIZES = [(80, 24), (140, 40)]
SCREENS = ("task-done", "task-failed", "config-yours", "config-available")

_DONE = {
    "run_id": "175dde92-0000",
    "result": {
        "model_name": "Qwen3.8-27B",
        "response": "A dictionary maps keys to values.",
        "metrics": {
            "input_tokens": 900,
            "output_tokens": 640,
            "total_tokens": 1540,
            "latency_ms": 2400,
            "cost_usd": 0.0042,
            "cost_savings_usd": 0.0381,
        },
    },
}
_FAILED: dict[str, object] = {"run_id": "r2", "status": "failed"}

Drive = Callable[[Pilot[int], cli_tui.OnexTui], Awaitable[None]]


async def _ask(pilot: Pilot[int], _app: cli_tui.OnexTui) -> None:
    await _type(pilot, "what is a dictionary")
    await pilot.press("enter")


async def _yours(pilot: Pilot[int], app: cli_tui.OnexTui) -> None:
    await config._config(pilot, app)


async def _available(pilot: Pilot[int], app: cli_tui.OnexTui) -> None:
    await config._config(pilot, app)
    await config._settle(pilot)
    await pilot.press("right")


def _case(name: str) -> tuple[cli_tui.OnexTui, Drive]:
    if name.startswith("task-"):
        document = _DONE if name == "task-done" else _FAILED
        return sup.app(_Runner([], captured=json.dumps(document) + "\n")), _ask
    app, _ = config._make(config._runner())
    return app, _yours if name == "config-yours" else _available


async def screen(
    name: str, size: tuple[int, int], folder: Path
) -> list[list[list[str]]]:
    """One screen with everything that varies between runs held still."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli_tui.LaunchStore, "_path", folder / "launches")
        patch.setattr(cli_tui.ThemeStore, "_path", folder / "theme")
        patch.setattr(cli_tui, "_version", lambda: "0.0.0")
        patch.setattr(cli_tui, "_folder", lambda _: "~/work")
        patch.setattr(cli_tui.OnexTui, "_pulse_welcome", lambda _: None)
        patch.setattr(cli_tui, "_default_read_server", lambda *_: {})
        # onex-latest only: a stored sign-in, and no name drawn for it.
        patch.setattr(
            cli_tui, "signed_in_account", lambda: "person@example.test", raising=False
        )
        patch.setattr(cli_tui.OnexTui, "_who", lambda _: Text(""), raising=False)
        (folder / "launches").write_text("1")
        app, drive = _case(name)
        async with app.run_test(size=size) as pilot:
            await sup.settle(pilot)
            await drive(pilot, app)
            await sup.settle(pilot)
            await sup.settle(pilot)
            for who in app.screen.query("#who").results(Widget):
                who.display = False
            for field in app.screen.query(Input):
                field.cursor_blink = False
            await sup.settle(pilot)
            return _cells(app)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("name", SCREENS)
async def test_the_screen_is_onex_latests(
    name: str, size: tuple[int, int], tmp_path: Path
) -> None:
    golden = GOLDEN / f"{name}-{size[0]}x{size[1]}.json"
    expected = json.loads(golden.read_text(encoding="utf-8"))
    shown = await screen(name, size, tmp_path)
    assert _text(shown) == _text(expected)
    assert shown == expected  # P3: colours and backgrounds too


def test_the_recorded_screens_can_tell_the_cases_apart() -> None:
    """Control: eight recordings, eight different screens."""
    recorded = {
        (GOLDEN / f"{name}-{w}x{h}.json").read_text(encoding="utf-8")
        for name in SCREENS
        for w, h in SIZES
    }
    assert len(recorded) == len(SCREENS) * len(SIZES)
