# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start screen is the one onex-latest draws, cell for cell (OMN-26688,
operator 2026-12-02; the amendment to OMN-26620 AC2 is still to be approved).

The files under ``fixtures/start_screen_onex_latest`` were recorded from the
onex-latest build's source by ``start_screen()`` below. This test never writes
them: a missing file fails it.

Not recorded, because it needs the sign-in node (OMN-25070): the signed-in name
at the top right, and the sign-in screen a signed-out person gets instead.

Failure modes:
  S1  at a roomy size the compact header is drawn instead of the large welcome.
  S2  at a small size the screen differs from onex-latest's.
  S3  the first-launch tips show at a launch where onex-latest does not show
      them, or are missing where it does.
  S4  the same words in another colour or weight.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from rich.text import Text
from textual.widget import Widget

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner

pytestmark = pytest.mark.unit

GOLDEN = Path(__file__).parent / "fixtures" / "start_screen_onex_latest"
SIZES = [(80, 24), (140, 40)]
LAUNCHES = ("first", "later")


def _cells(app: cli_tui.OnexTui) -> list[list[list[str]]]:
    """Each row as runs of [text, style]; neighbours of one style are joined."""
    rows: list[list[list[str]]] = []
    for strip in app.screen._compositor.render_strips():
        runs: list[list[str]] = []
        for segment in strip:
            style = str(segment.style or "")
            if runs and runs[-1][1] == style:
                runs[-1][0] += segment.text
            else:
                runs.append([segment.text, style])
        rows.append(runs)
    return rows


async def start_screen(
    size: tuple[int, int], launch: str, folder: Path
) -> list[list[list[str]]]:
    """The start screen with everything that varies between runs held still."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli_tui.LaunchStore, "_path", folder / "launches")
        patch.setattr(cli_tui.ThemeStore, "_path", folder / "theme")
        patch.setattr(cli_tui, "_version", lambda: "0.0.0")
        patch.setattr(cli_tui, "_folder", lambda _: "~/work")
        patch.setattr(cli_tui.OnexTui, "_pulse_welcome", lambda _: None)
        # onex-latest only: a stored sign-in, and no name drawn for it.
        patch.setattr(
            cli_tui, "signed_in_account", lambda: "person@example.test", raising=False
        )
        patch.setattr(cli_tui.OnexTui, "_who", lambda _: Text(""), raising=False)
        (folder / "launches").write_text("0" if launch == "first" else "1")
        app = sup.app(_Runner([]))
        async with app.run_test(size=size) as pilot:
            await sup.settle(pilot)
            for who in app.screen.query("#who").results(Widget):
                who.display = False
            await sup.settle(pilot)
            return _cells(app)


def _text(rows: list[list[list[str]]]) -> str:
    return "\n".join("".join(run[0] for run in row).rstrip() for row in rows)


@pytest.mark.parametrize("launch", LAUNCHES)
@pytest.mark.parametrize("size", SIZES)
async def test_the_start_screen_is_onex_latests(
    size: tuple[int, int], launch: str, tmp_path: Path
) -> None:
    golden = GOLDEN / f"{size[0]}x{size[1]}-{launch}.json"
    expected = json.loads(golden.read_text(encoding="utf-8"))
    shown = await start_screen(size, launch, tmp_path)
    assert _text(shown) == _text(expected)
    assert shown == expected  # S4: the colours and weights too


def test_the_recorded_screens_can_tell_the_cases_apart() -> None:
    """Control: the four recordings are four different screens."""
    recorded = {
        (GOLDEN / f"{w}x{h}-{launch}.json").read_text(encoding="utf-8")
        for w, h in SIZES
        for launch in LAUNCHES
    }
    assert len(recorded) == len(SIZES) * len(LAUNCHES)


async def test_two_runs_draw_the_same_screen(tmp_path: Path) -> None:
    """Control: nothing left unfrozen changes between runs."""
    first = await start_screen((140, 40), "first", tmp_path)
    await asyncio.sleep(1.2)
    assert await start_screen((140, 40), "first", tmp_path) == first
