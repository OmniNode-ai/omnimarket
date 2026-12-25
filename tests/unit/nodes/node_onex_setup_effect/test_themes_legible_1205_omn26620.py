"""Every theme the onex TUI offers is legible (OMN-26620, operator 2026-12-05:
"check all theme and make it better ... verify and fix it all").

Measured on 2026-12-05 with the colours the TUI resolves: onex-dark passed;
onex-light and the Textual themes fell short in up to 29 places each, because a
theme that does not set onex's own colours took onex-dark's (grey text, switch
tracks, the selected row's tint), so a light theme drew light grey on white.

  L1  in every theme, every text role reads 4.5:1 on each ground it is drawn
      on (the page, panels, the selected row, chips, the open tab), and
      borders, switch tracks and route marks 3:1 on the page (WCAG 1.4.3,
      1.4.11). A theme on the terminal's own ground is measured on white or
      black. The ANSI themes take the terminal's palette and are not measured.
  L2  the colours Python draws with and the CSS variables agree, theme by theme.
  L3  onex's own themes are not changed by the pass: they state what they paint.
  L4  a theme keeps its own colours: a word is moved only as far as it needs,
      never to near white or black (the first pass on 2026-12-05 turned nord's
      orange and blue to #F7EEDA and #E6F1F4 by lightening the selected row).
"""

from __future__ import annotations

from typing import Any

import pytest
from textual.color import Color
from textual.theme import BUILTIN_THEMES

from omnimarket.nodes.node_onex_setup_effect.cli_selection import TINT
from omnimarket.nodes.node_onex_setup_effect.cli_theme import colours_for, legible
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup

_TEXT = (
    "foreground",
    "muted",
    "primary",
    "secondary",
    "accent",
    "success",
    "warning",
    "error",
    "info",
)
_MARKS = ("border", "toggle_on", "toggle_off", "route_cheap", "route_fallback")


def _ratio(a: Color, b: Color) -> float:
    def light(c: Color) -> float:
        parts = [x / 255 for x in (c.r, c.g, c.b)]
        lin = [
            p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts
        ]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    high, low = sorted((light(a), light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _measured(the_app: Any) -> tuple[list[str], list[str]]:
    """Shortfalls (L1) and disagreements (L2) in the theme on screen."""
    found = the_app.get_css_variables()
    tokens = colours_for(the_app)
    page = Color.parse("#000000" if tokens.dark else "#FFFFFF")

    def ground(name: str) -> Color:
        c = Color.parse(found[name])
        return page if c.ansi is not None else c

    grounds = {
        "page": ground("background"),
        "panel": ground("surface"),
        # The status bar and windows are painted $panel (review R2, 2026-12-06).
        "$panel": ground("panel"),
        "selected row": Color.parse(found[TINT]),
        "chip": Color.parse(tokens.chip),
        "open tab": Color.parse(tokens.tab_open_fill),
    }
    short = []
    for role in _TEXT:
        # What Python draws with, and what CSS paints (Textual shifts a colour
        # slightly as it paints it: the 2026-12-05 audit found 4.41 there).
        drawn = {"": getattr(tokens, role)}
        if found.get(role):
            drawn["$"] = found[role]
        for kind, value in drawn.items():
            ink = Color.parse(value)
            if ink.ansi is not None:
                continue
            for where, under in grounds.items():
                got = _ratio(ink, under)
                if got < 4.5:
                    short.append(f"{kind}{role} on {where} {got:.2f}")
    for mark in _MARKS:
        got = _ratio(Color.parse(getattr(tokens, mark)), grounds["page"])
        if got < 3.0:
            short.append(f"{mark} {got:.2f}")
    differ = [
        f"{token} {getattr(tokens, token)} vs ${variable} {found.get(variable)}"
        for token, variable in (
            ("muted", "muted"),
            ("border", "border"),
            ("chip", "chip"),
            ("toggle_on", "toggle-on"),
            ("toggle_off", "toggle-off"),
        )
        if Color.parse(getattr(tokens, token)) != Color.parse(found[variable])
    ]
    return short, differ


async def test_every_theme_is_legible() -> None:
    """L1, L2."""
    the_app = sup.app()
    report: dict[str, list[str]] = {}
    async with the_app.run_test(size=(100, 30)) as pilot:
        await sup.start(pilot)
        names = sorted(n for n in the_app.available_themes if not n.startswith("ansi"))
        assert {"onex-dark", "onex-light"} <= set(names), names
        for name in names:
            the_app.theme = name
            await pilot.pause()
            short, differ = _measured(the_app)
            if short or differ:
                report[name] = short + differ
    assert not report, "\n".join(f"{k}: {v}" for k, v in report.items())


async def test_a_theme_keeps_its_own_colours() -> None:
    """L4: nord's orange warning already reads, so it stays exactly as nord
    declares it; its blue primary moves only as far as it must (it is short on
    the open tab's fill), keeping its hue and well short of white. The first
    pass made them #F7EEDA and #E6F1F4."""
    the_app = sup.app()
    async with the_app.run_test(size=(100, 30)) as pilot:
        await sup.start(pilot)
        the_app.theme = "nord"
        await pilot.pause()
        tokens = colours_for(the_app)
    nord = BUILTIN_THEMES["nord"]  # as declared: read once, never resolved twice
    warning = Color.parse(tokens.warning)
    assert warning == Color.parse(str(nord.warning)), tokens.warning
    declared, primary = Color.parse(str(nord.primary)), Color.parse(tokens.primary)
    assert abs(primary.hsl.h - declared.hsl.h) < 0.03, (tokens.primary, nord.primary)
    assert primary.hsl.l <= 0.85, tokens.primary  # not near white


@pytest.mark.parametrize("name", ["onex-dark", "onex-light"])
def test_onex_themes_are_left_as_they_are(name: str) -> None:
    """L3: onex's own themes state the colours they paint, so the design file
    is what is on screen (onex-light was set to the pass's colours 2026-12-05)."""
    design = tui_design()
    theme = design.theme if name == design.theme.name else design.themes[name]
    assert legible(theme) == theme
