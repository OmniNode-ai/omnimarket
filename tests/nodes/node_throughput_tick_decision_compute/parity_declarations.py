# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the captured parity cases assume about bot authors (OMN-28574)."""

from __future__ import annotations

from typing import Any


def declaring_every_bot(request: dict[str, Any]) -> dict[str, Any]:
    """The retired script counted every bot as waiting, so a captured case declares each of its bots."""
    state = request.get("watcher_state")
    prs = state.get("prs") if isinstance(state, dict) else None
    rows = prs.values() if isinstance(prs, dict) else []
    facts = [row.get("facts") for row in rows if isinstance(row, dict)]
    bots = sorted(
        {
            str(f.get("author") or "")
            for f in facts
            if isinstance(f, dict) and f.get("author_is_bot")
        }
    )
    return {**request, "our_bot_logins": bots} if bots else request
