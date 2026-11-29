# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC10 (OMN-26620): a task card's bar colour tells the cheap-model route from the
Claude fallback, and both colours are named roles in tui_design.yaml.

Read on dev (5a32763892): ``TaskCard.bar_colour_token`` picks the colour by the
card's state alone, so a running task on the Claude fallback is drawn in the
cheap-model colour, and a finished task is drawn in the success colour whichever
route answered it.

Failure modes:
  R1  a running card on the Claude fallback has the cheap-model bar colour.
  R2  a finished card on the Claude fallback has the same bar colour as a
      finished cheap-model card.
  R3  a route's bar colour is not a theme role read from tui_design.yaml, or the
      drawn bar is not that role's colour in the theme on screen.
  R4  a failed card loses its error colour because of its route.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from rich.style import Style

from omnimarket.nodes.node_onex_setup_effect.cli_tui import TaskCard

pytestmark = pytest.mark.unit

_DESIGN = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_onex_setup_effect/tui_design.yaml"
)


def _yaml() -> dict[str, Any]:
    loaded = yaml.safe_load(_DESIGN.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _card(state: str, route: str) -> TaskCard:
    return TaskCard({"state": state, "route": route, "model": "m", "task": "t"})


def _drawn(card: TaskCard) -> str:
    """The colour the bar line is drawn in, as #rrggbb."""
    style = card.lines()[0].style
    parsed = Style.parse(style) if isinstance(style, str) else style
    assert parsed.color is not None
    assert parsed.color.triplet is not None
    return parsed.color.triplet.hex.lower()


@pytest.mark.parametrize("state", ["running", "done"])
def test_card_bar_by_route(state: str) -> None:
    """R1, R2, R3: the cheap-model and Claude-fallback cards differ, each in its
    own role's colour from tui_design.yaml."""
    design = _yaml()
    theme = design["theme"]
    cheap, fallback = _card(state, "cheap"), _card(state, "fallback")
    assert cheap.bar_colour_token() != fallback.bar_colour_token(), state
    for card in (cheap, fallback):
        token = card.bar_colour_token()
        assert token in theme, (token, "not a theme role in tui_design.yaml")
        assert _drawn(card) == str(theme[token]).lower(), token
    assert _drawn(cheap) != _drawn(fallback), state
    # The Claude fallback is drawn in the fallback role named in the file.
    assert fallback.bar_colour_token() == "route_fallback"


def test_a_failed_card_keeps_the_error_colour_on_either_route() -> None:
    """R4."""
    error = _yaml()["task_card"]["bar_colours"]["failed"]
    for route in ("cheap", "fallback"):
        assert _card("failed", route).bar_colour_token() == error, route
