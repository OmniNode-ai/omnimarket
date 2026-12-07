# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC5: resolve TUI text colours from the active theme.

Colours for TUI text are drawn from the theme on screen: an onex theme's own
tokens from tui_design.yaml, or a Textual built-in theme's colours under the
same names. Text built with no TUI running uses the default theme.
"""

from __future__ import annotations

from collections.abc import MutableMapping, Sequence
from functools import lru_cache
from typing import Any, cast

from rich.errors import StyleSyntaxError
from rich.style import Style
from rich.text import Span, Text
from textual._context import active_app
from textual.app import App
from textual.color import Color, ColorParseError
from textual.theme import Theme

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiContrast,
    ModelTuiTheme,
    tui_design,
)

#: info and boost have no Textual variable so a built-in theme keeps the default's.
_BUILT_IN: dict[str, str] = {
    "primary": "primary",
    "secondary": "secondary",
    "accent": "accent",
    "success": "success",
    "warning": "warning",
    "error": "error",
    "foreground": "foreground",
    "background": "background",
    "surface": "surface",
    "panel": "panel",
    "border": "border",
    "chip": "chip",
    "route_cheap": "route-cheap",
    "route_fallback": "route-fallback",
    # onex's own, set on a built-in theme once it has been made legible.
    "info": "info",
    "muted": "muted",
    "toggle_on": "toggle-on",
    "toggle_off": "toggle-off",
    "tab_open_fill": "tab-open-fill",
}

#: The colours a Textual theme declares itself (the rest it derives).
_DECLARED = frozenset(
    {
        "primary",
        "secondary",
        "accent",
        "success",
        "warning",
        "error",
        "foreground",
        "background",
        "surface",
        "panel",
    }
)
#: The colour roles words are drawn in.
_TEXT = (
    "foreground",
    "muted",
    "primary",
    "secondary",
    "accent",
    "success",
    "info",
    "warning",
    "error",
    "violet",
    "faster",
)
#: The roles drawn as marks: lines, tracks and bars, not words.
_MARKS = ("border", "toggle_on", "toggle_off", "route_cheap", "route_fallback")
#: onex's own CSS variables, and the colour each one is.
ONEX_VARIABLES = {
    "border": "border",
    "chip": "chip",
    "muted": "muted",
    "info": "info",
    "toggle-on": "toggle_on",
    "toggle-off": "toggle_off",
    "tab-open-fill": "tab_open_fill",
    "route-cheap": "route_cheap",
    "route-fallback": "route_fallback",
}

#: Textual's own $foreground-muted is the foreground at this alpha, i.e. how much of the foreground muted text keeps over the background.
_MUTED: float = 0.6

_BUILT: dict[tuple[int, str], ModelTuiTheme] = {}


def theme_label(name: str) -> str:
    """A theme by its plain name: onex's own as Dark and Light, a terminal theme
    after "Terminal", any other by its own name in words (screen review R1-16)."""
    words = tui_design().words
    own = words.get("theme_name_" + name.replace("-", "_"))
    if own:
        return own
    if name.startswith("ansi-"):
        return f"{words['theme_name_terminal']} {name[5:].replace('-', ' ')}"
    text = name.replace("-", " ").replace("_", " ")
    return text[:1].upper() + text[1:]


#: An ANSI theme's tokens: words in the terminal's own foreground, muted
#: words its bright black, states its named colours; no truecolour of
#: onex-dark's, which reads 1.2:1 on a light terminal (Amendment 23, AC155).
_TERMINAL_TOKENS: dict[str, Any] = {
    "ground": "terminal",
    "foreground": "ansi_default",
    "primary": "ansi_default",
    "secondary": "ansi_default",
    "accent": "ansi_default",
    "info": "ansi_blue",
    "success": "ansi_green",
    "warning": "ansi_bright_red",
    "error": "ansi_red",
    "muted": "ansi_bright_black",
    "background": "ansi_default",
    "surface": "ansi_default",
    "panel": "ansi_default",
    "border": "ansi_bright_black",
    "chip": "ansi_default",
    "toggle_on": "ansi_green",
    "toggle_off": "ansi_bright_black",
    "tab_open_fill": "ansi_default",
    "route_cheap": "ansi_green",
    "route_fallback": "ansi_magenta",
    "violet": "ansi_magenta",
    "faster": "ansi_yellow",
    "select_tint": None,
}


def rich_colour(value: str) -> str:
    """A token as Rich names it: ansi_green is Rich's color(2). Not "green":
    Textual reads a Text's own style as CSS, where green is #008000
    truecolour (Amendment 23, AC155)."""
    if not value.startswith("ansi_"):
        return value
    number = Color.parse(value).ansi
    return "default" if number is None or number < 0 else f"color({number})"


#: Terminals that draw truecolour but are not named so by TERM.
_TRUECOLOUR_TERMS = frozenset(
    {"xterm-ghostty", "ghostty", "xterm-kitty", "wezterm", "alacritty"}
)


def restore_truecolour(env: MutableMapping[str, str]) -> None:
    """Say COLORTERM again where ssh dropped it: without it these terminals are
    taken for 16-colour ones and the whole screen turns grey."""
    if not env.get("COLORTERM") and env.get("TERM", "") in _TRUECOLOUR_TERMS:
        env["COLORTERM"] = "truecolor"


def _plain(value: str | None) -> Color | None:
    """A colour Rich can draw, or None for an ANSI name or a relative value."""
    if value is None:
        return None
    try:
        color = Color.parse(value)
    except ColorParseError:
        return None
    if color.ansi is not None:
        return None
    return color


def contrast(first: Color, second: Color) -> float:
    """The contrast of two solid colours, 1 to 21 (WCAG 2)."""

    def light(colour: Color) -> float:
        parts = [part / 255 for part in (colour.r, colour.g, colour.b)]
        lin = [
            p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts
        ]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    high, low = sorted((light(first), light(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def best_ink(ground: str, *inks: str) -> str:
    """Of ``inks``, the one that reads best on ``ground``; the first when a
    colour has no value to measure (an ANSI name)."""
    under = _plain(ground)
    measured = [(colour, ink) for ink in inks if (colour := _plain(ink)) is not None]
    if under is None or not measured:
        return inks[0]
    return max(measured, key=lambda pair: contrast(pair[0], under))[1]


def measurable(theme: Theme) -> bool:
    """Whether a theme's colours have values: an ANSI theme takes the
    terminal's own palette, which no one here can measure or move."""
    variables = theme.to_color_system().generate()
    return all(
        _plain(variables.get(name)) is not None
        for name in ("foreground", "primary", "error")
    )


def _toward(colour: Color, grounds: Sequence[Color], least: float, end: Color) -> Color:
    """``colour`` moved toward ``end`` until it reads ``least`` on every ground."""
    step = tui_design().contrast.step
    moved, share = colour, 0.0
    while min(contrast(moved, ground) for ground in grounds) < least and share < 1:
        share = min(share + step, 1.0)
        moved = colour.blend(end, share)
    return moved


def legible(tokens: ModelTuiTheme) -> ModelTuiTheme:
    """``tokens`` with each word colour at the design's contrast on the page,
    panels, the status bar, the selected row, chips and the open tab, and each mark at the
    design's contrast on the page; a theme that already reads is returned as
    it is (operator 2026-12-05)."""
    design = tui_design()
    return _legible(tokens, design.contrast, design.selection.tint)


@lru_cache(maxsize=64)
def _legible(
    tokens: ModelTuiTheme, rule: ModelTuiContrast, share: float
) -> ModelTuiTheme:
    if _plain(tokens.foreground) is None:
        return tokens  # an ANSI theme: the terminal's colours, not ours
    page = Color.parse(rule.dark if tokens.dark else rule.light)
    end = Color.parse(rule.light if tokens.dark else rule.dark)
    terminal = tokens.ground == "terminal"

    def ground(value: str) -> Color:
        colour = _plain(value)
        return page if terminal or colour is None else colour

    base, panel = ground(tokens.background), ground(tokens.surface)
    # The status bar and windows are painted $panel (review R2, 2026-12-06).
    bar = ground(tokens.panel)
    under = _plain(tokens.surface) or page  # the selected row's tint is painted
    text, marks = rule.text + rule.margin, rule.marks + rule.margin
    updates: dict[str, Color] = {}
    for name in _MARKS:
        colour = _plain(getattr(tokens, name))
        if colour is not None:
            updates[name] = _toward(colour, (base, panel), marks, end)
    fills = tuple(
        colour
        for colour in (_plain(tokens.chip), _plain(tokens.tab_open_fill))
        if colour is not None
    )
    # Words keep their theme's colour where they read; one short of it moves
    # toward light or dark on the page, panels, chips and the open tab.
    roles = {
        name: _toward(colour, (base, panel, bar, *fills), text, end)
        for name in _TEXT
        if (colour := _plain(getattr(tokens, name))) is not None
    }
    updates.update(roles)
    # The selected row: the design's tint, made fainter for a theme whose
    # words would not read on it; at the faintest, the words move instead.
    accent = roles.get("accent") or _plain(tokens.accent) or end
    tint = share
    while (
        tint > rule.least_tint
        and min(
            contrast(colour, under.blend(accent, tint, alpha=1.0))
            for colour in roles.values()
        )
        < text
    ):
        tint = max(round(tint - 0.01, 2), rule.least_tint)
    selected = under.blend(accent, tint, alpha=1.0)
    # A tint the theme declares stands wherever every word reads on it.
    declared = _plain(tokens.select_tint)
    if declared is not None and all(
        contrast(colour, declared) >= text for colour in roles.values()
    ):
        selected, tint = declared, -1.0
    for name, colour in roles.items():
        updates[name] = _toward(colour, (base, panel, bar, *fills, selected), text, end)
    changed: dict[str, str | None] = {
        name: colour.hex6
        for name, colour in updates.items()
        if _plain(getattr(tokens, name)) != colour
    }
    # A declared tint the words could not be read on is replaced too (F7).
    if (tint != share or declared is not None) and declared != selected:
        changed["select_tint"] = selected.hex6
    return tokens.model_copy(update=changed) if changed else tokens


def _from_built_in(theme: Theme, default: ModelTuiTheme) -> ModelTuiTheme:
    """The default tokens, each one the Textual theme defines replaced by its
    colour; onex's own that it does not set made from its own palette, so a
    light theme never takes the dark default's grey (2026-12-05)."""
    variables: dict[str, str] = theme.to_color_system().generate()
    variables.update(theme.variables)
    updates: dict[str, Any] = {
        "name": theme.name,
        "dark": theme.dark,
        "ground": "black",
    }
    for token, variable in _BUILT_IN.items():
        # As the theme declares it where it does: Textual's colour system
        # shifts a colour a step each time it resolves it (2026-12-05).
        declared = getattr(theme, variable, None) if variable in _DECLARED else None
        colour = _plain(declared) or _plain(variables.get(variable))
        if colour is not None:
            updates[token] = colour.hex6
    background = _plain(variables.get("background"))
    foreground = _plain(variables.get("foreground"))
    if background is None or foreground is None:
        return default.model_copy(update={**updates, **_TERMINAL_TOKENS})
    surface = _plain(variables.get("surface")) or background
    accent = _plain(variables.get("accent")) or foreground
    success = _plain(variables.get("success")) or foreground
    share = tui_design().contrast.derive
    made = {
        "muted": background.blend(foreground, share.muted),
        "chip": surface.blend(foreground, share.chip),
        "tab_open_fill": surface.blend(accent, share.open_tab),
        "toggle_on": background.blend(success, share.toggle_on),
        "toggle_off": background.blend(foreground, share.toggle_off),
    }
    for token, colour in made.items():
        if _plain(theme.variables.get(_BUILT_IN[token])) is None:
            updates[token] = colour.hex6
    if _plain(theme.variables.get("info")) is None and "secondary" in updates:
        updates["info"] = updates["secondary"]
    return default.model_copy(update=updates)


def terminal_palette() -> bool:
    """Whether the theme on screen takes the terminal's own colours (an ANSI
    theme): no fill of ours can be measured against the terminal's text, so
    none is painted (OMN-26620 Amendment 23, item 43)."""
    app = active_app.get(None)
    return app is not None and not measurable(app.current_theme)


def recolour(text: Text, old: ModelTuiTheme, new: ModelTuiTheme) -> Text:
    """``text`` drawn in ``old``'s colours, drawn again in ``new``'s: each
    colour that is one of old's roles becomes that role in new, so a line
    written before a theme change reads in the new theme (Amendment 23, 44)."""
    swap: dict[str, str] = {}

    def key(value: str | None) -> str | None:
        # A colour as drawn: its hex, or its ANSI name (Amendment 23, AC155).
        if value is None:
            return None
        plain = _plain(value)
        return plain.hex6.lower() if plain is not None else rich_colour(value)

    for role in (*_TEXT, *_MARKS, "chip"):
        before = key(getattr(old, role, None))
        after = getattr(new, role, None)
        if before is not None and after is not None:
            swap.setdefault(before, key(after) or after)

    def moved(style: str | Style) -> str | Style:
        parsed = Style.parse(style) if isinstance(style, str) else style
        changes: dict[str, str] = {}
        for part in ("color", "bgcolor"):
            colour = getattr(parsed, part)
            if colour is None:
                continue
            drawn = (
                colour.triplet.hex.lower()
                if colour.triplet is not None
                else colour.name
            )
            wanted = swap.get(drawn)
            if wanted is not None and wanted != drawn:
                changes[part] = wanted
        if not changes:
            return style
        return parsed + Style(
            color=changes.get("color"), bgcolor=changes.get("bgcolor")
        )

    again = text.copy()
    again.style = moved(text.style)
    again.spans = [Span(s.start, s.end, moved(s.style)) for s in text.spans]
    return again


def built_in_tokens(theme: Theme) -> ModelTuiTheme:
    """A Textual theme's colours under onex's names, made legible."""
    return legible(_from_built_in(theme, tui_design().theme))


def colours_for(app: App[Any]) -> ModelTuiTheme:
    """The colour tokens of ``app``'s theme; the default for an app that is not
    the onex TUI (it has not registered the onex themes)."""
    design = tui_design()
    default = design.theme
    if default.name not in app.available_themes:
        return legible(default)
    name = str(app.theme)
    if name == default.name:
        return legible(default)
    if name in design.themes:
        return legible(design.themes[name])
    key = (id(app), name)
    if key not in _BUILT:
        _BUILT.clear()  # one app draws at a time; a stale one is never served
        _BUILT[key] = legible(_from_built_in(app.current_theme, default))
    return _BUILT[key]


def active_colours() -> ModelTuiTheme:
    """The colour tokens of the TUI drawing now, or the default with none running."""
    app = active_app.get(None)
    if app is None:
        return tui_design().theme
    return colours_for(app)


class _AnsiStyle(Style):
    """A Rich style holding an ANSI colour. Textual reads a Text's own
    style string as CSS, where "color(2)" is not a colour and the words
    lose their state colour; a Style object keeps color(2) as ANSI green
    (OMN-26620 Amendment 23, AC155). Adding words ("bold") still works."""

    def __add__(self, other: Style | str | None) -> Style:
        added = Style.__add__(
            self, Style.parse(other) if isinstance(other, str) else other
        )
        return _ansi_style(added)

    def __radd__(self, other: Style | str) -> Style:
        # Python asks a subclass first, so a Style on the left lands here too.
        before = Style.parse(other) if isinstance(other, str) else other
        return _ansi_style(Style.__add__(before, self))

    def __contains__(self, word: str) -> bool:
        return word in str(self)

    def __getattr__(self, name: str) -> Any:
        # Read as its words where a caller treats a style as text
        # (accent.replace("bold", "")): the result is a plain string.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(str(self), name)


def style(token: str, *extra: str) -> str:
    """
    A Rich style from a design colour token in the theme on screen, e.g.
    ``style("error", "bold")``. An ANSI colour comes as a Style object so
    it stays ANSI as a Text's own style too (Amendment 23, AC155).
    """
    value = str(getattr(active_colours(), token))
    definition = " ".join((*extra, rich_colour(value)))
    if not value.startswith("ansi_"):
        return definition
    try:
        parsed = Style.parse(definition)
    except StyleSyntaxError:
        return definition
    # Typed as text for its callers: it answers str's methods, + and "in"
    # with its words (_AnsiStyle), and Rich and Textual take it as a Style.
    return cast(str, _ansi_style(parsed))


def _ansi_style(parsed: Style) -> _AnsiStyle:
    made = _AnsiStyle(
        color=parsed.color,
        bgcolor=parsed.bgcolor,
        bold=parsed.bold,
        dim=parsed.dim,
        italic=parsed.italic,
        underline=parsed.underline,
        reverse=parsed.reverse,
        strike=parsed.strike,
    )
    return made
