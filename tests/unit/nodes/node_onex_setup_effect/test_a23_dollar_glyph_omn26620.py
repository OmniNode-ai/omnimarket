# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Dashboard's large money figures show a large dollar sign a person can
read (OMN-26620 Amendment 23, Dashboard tiles).

Failure modes, seen on 2026-12-06 in the Saved tile:
  R1  the large "$" was drawn from half blocks as a barred C, so "$3.69" did
      not look like money;
  R2  a small plain "$" beside the large digits was not what the operator
      wanted (operator choice 2026-12-06: a large S with the stem showing
      through the top and the bottom).
"""

from __future__ import annotations

from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import big_number
from omnimarket.nodes.node_onex_setup_effect.cli_tui import tui_design

_BARRED_C = ["▄█▀", "▀█▄", " ▀ "]


def test_the_large_dollar_is_drawn_large_at_the_digits_width() -> None:
    font = tui_design().dashboard.digits
    glyph = font["$"]
    assert len(glyph) == len(font["0"]), glyph
    assert {len(row) for row in glyph} == {len(font["0"][0])}, glyph
    assert "$" not in "".join(glyph), glyph
    assert glyph != _BARRED_C, glyph


def test_the_stem_shows_above_and_below_the_s() -> None:
    glyph = tui_design().dashboard.digits["$"]
    middle = len(glyph[0]) // 2
    assert glyph[0][middle] == "█", glyph
    assert glyph[-1][middle] == "█", glyph


def test_a_large_money_figure_keeps_one_width_per_row() -> None:
    rows = big_number("$3.69", tui_design().dashboard.digits)
    assert len({len(row) for row in rows}) == 1, rows
