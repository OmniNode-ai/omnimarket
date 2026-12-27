# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The colours of onex for a command that prints lines: by role, from tui_design.yaml
(OMN-26620 AC10). A command never names a colour itself."""

from __future__ import annotations


def terminal_colour(role: str) -> str:
    """The terminal's own colour for ``role``, as click names it."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    return str(tui_design().terminal_tokens[role]).removeprefix("ansi_")


def main_colour() -> tuple[int, int, int]:
    """The main colour of the onex theme, in red, green and blue."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    red, green, blue = bytes.fromhex(tui_design().theme.primary[1:])
    return red, green, blue


__all__ = ["main_colour", "terminal_colour"]
