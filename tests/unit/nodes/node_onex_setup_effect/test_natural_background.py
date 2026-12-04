"""OMN-26620: which background the TUI paints.

Replaced by AC23 (D+): the approved mockups paint the theme's own background
(#111318 dark, white light), so the default ground is the painted one. The
``ground: terminal`` switch still lets the terminal's background show.

Failure modes:
  1. the screen is not painted with the theme's background;
  2. the yaml switch cannot give the terminal's background back;
  3. text colours fall below a readable contrast on the painted ground.
"""

from __future__ import annotations

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

_FILLS_THE_TERMINAL_SHOWS_THROUGH = {"default", "color(7)", "None"}


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Qwen3.8-27B", delegation=True)


def _backgrounds(app: OnexTui) -> set[str]:
    fills: set[str] = set()
    for strip in app.screen._compositor.render_strips():
        for segment in strip:
            style = segment.style
            fills.add(str(style.bgcolor.name) if style and style.bgcolor else "None")
    return fills


async def test_the_screen_paints_the_theme_background() -> None:
    """Replaced by AC23 (D+): the start screen shows the theme's background."""
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        fills = _backgrounds(app)
    assert tui_design().theme.background.lower() in {f.lower() for f in fills}, fills


def test_the_yaml_switch_gives_the_terminal_background_back() -> None:
    theme = tui_design().theme
    natural = theme.paint(ground="terminal")
    painted = theme.paint(ground="black")
    assert natural.ansi is True
    assert painted.ansi is False
    assert painted.background == theme.background
    assert painted.surface == theme.surface


def test_the_default_ground_is_painted() -> None:
    """Replaced by AC23 (D+)."""
    assert tui_design().theme.ground == "black"


def _luminance(colour: str) -> float:
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [
        c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    ]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(foreground: str, background: str) -> float:
    a, b = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def test_text_stays_readable_on_the_painted_ground() -> None:
    """Replaced by AC23 (D+): measured on the theme's own background."""
    theme = tui_design().theme
    for colour, name in (
        (theme.foreground, "text"),
        (theme.muted, "muted text"),
        (theme.primary, "accent text"),
    ):
        got = _contrast(colour, theme.background)
        assert got >= 4.5, f"{name} {colour} is {got:.2f}"
