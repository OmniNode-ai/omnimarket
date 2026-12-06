# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Dashboard's large money figures show a dollar sign a person can read
(OMN-26620 Amendment 23, Dashboard tiles).

Failure mode, seen on 2026-12-06 in the Saved tile: the large "$" was drawn
from half blocks and read as a barred C, so "$3.69" did not look like money.
The large form is the real "$" character in the top row, as a currency sign
beside large figures, so it reads the same in every terminal font.
"""

from __future__ import annotations

from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import big_number
from omnimarket.nodes.node_onex_setup_effect.cli_tui import tui_design


def test_the_large_dollar_is_a_real_dollar_sign_in_the_top_row() -> None:
    font = tui_design().dashboard.digits
    glyph = font["$"]
    assert glyph[0].strip() == "$", glyph
    assert all(not row.strip() for row in glyph[1:]), glyph


def test_a_large_money_figure_starts_with_a_readable_dollar() -> None:
    font = tui_design().dashboard.digits
    rows = big_number("$3.69", font)
    assert rows[0].startswith("$ "), rows
    assert "$" not in "".join(rows[1:]), rows
    assert len({len(row) for row in rows}) == 1, rows
