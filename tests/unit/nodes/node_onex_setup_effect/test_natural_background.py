"""OMN-26620: which background the TUI paints.

Operator 2026-12-04: the terminal's own, in both onex themes (``ground:
terminal``). The ``black`` switch can still paint the theme's own.

Failure modes:
  1. the screen paints a background over the terminal's;
  2. the yaml switch cannot give either ground back;
  3. text colours fall below a readable contrast on the theme's ground.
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


async def test_the_screen_shows_the_terminal_background() -> None:
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        fills = _backgrounds(app)
    painted = tui_design().theme.background.lower()
    assert painted not in {f.lower() for f in fills}, fills
    assert fills & _FILLS_THE_TERMINAL_SHOWS_THROUGH, fills


def test_the_yaml_switch_gives_the_terminal_background_back() -> None:
    theme = tui_design().theme
    natural = theme.paint(ground="terminal")
    painted = theme.paint(ground="black")
    assert natural.ansi is True
    assert painted.ansi is False
    assert painted.background == theme.background
    assert painted.surface == theme.surface


def test_the_default_ground_is_the_terminal() -> None:
    assert tui_design().theme.ground == "terminal"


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
