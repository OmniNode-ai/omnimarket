# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The keys of the Dashboard page, and how a token count is written.

Every word comes from tui_design.yaml through ``say`` (OMN-26620 AC26).
"""

from __future__ import annotations

from collections.abc import Callable

from rich.text import Text

Say = Callable[..., str]
Style = Callable[[str], str]


def keys_line(line: str, *, say: Say, style: Style) -> Text:
    """ "key words · key words", each key bold."""
    text = Text()
    for at, part in enumerate(line.split(say("hint_separator"))):
        key, _, words = part.strip().partition(" ")
        if at:
            text.append("  " + say("hint_separator").strip() + "  ", style("muted"))
        text.append(key, f"bold {style('foreground')}")
        text.append(" " + words, style("muted"))
    return text


def compact_tokens(count: int) -> str:
    """A token count as the metering table writes it: 950, 10.8k, 1.2M."""
    # Rounded the way it is shown: 999,950 is "1.0M", never "1000.0k".
    if round(count / 1_000, 1) >= 1_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)
