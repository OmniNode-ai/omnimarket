# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rows of the provider list on /config: which ones, and in what order (OMN-26620)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Final

from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    ModelSetupPickerProvider,
)
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _SERVERS,
    _SETUP_HANDLER,
    _lazy,
    _say,
)

__all__ = [
    "GAP_ABOVE",
    "GAP_BELOW",
    "HEAD_ROW",
    "NONE_ROW",
    "HandlerSetupProviderRows",
    "spaced",
]

#: Row keys that are no provider: a heading, a sentence, and the blank rows.
NONE_ROW: Final = "_none"
HEAD_ROW: Final = "_head"
GAP_ABOVE: Final = "_gap1"
GAP_BELOW: Final = "_gap2"


class HandlerSetupProviderRows:
    """What the list on /config shows for a search."""

    def handle(
        self,
        wanted: str,
        offered: Sequence[ModelSetupPickerProvider],
        mine: Collection[str],
        servers: Sequence[tuple[str, str]],
    ) -> list[tuple[str, str]]:
        """(row key, name): yours, then what can be added, each provider listed
        once and the servers found on this computer first; a search narrows both
        lists, and a server's name also finds the row that adds one by its address."""

        def matches(entry: ModelSetupPickerProvider) -> bool:
            said = f"{entry.label} {entry.provider}"
            if wanted and entry.provider == _lazy(_SETUP_HANDLER).LOCAL_URL_PROVIDER:
                for kind in _lazy(_SERVERS).server_kinds():
                    said += f" {kind.name} {' '.join(kind.typed)}"
            return wanted in said.casefold()

        shown = [e for e in offered if matches(e)]
        yours = [(e.provider, e.label) for e in shown if e.provider in mine]
        rest = [(key, name) for key, name in servers if wanted in name.casefold()]
        rest += [(e.provider, e.label) for e in shown if e.provider not in mine]
        rows = list(yours)
        if not wanted and not yours:
            rows.append((NONE_ROW, _say("config_none_added")))
        if rest:
            rows.append((HEAD_ROW, _say("config_available")))
            rows.extend(rest)
        if wanted and not yours and not rest:
            rows.append((NONE_ROW, _say("config_none_found")))
        return rows


def spaced(rows: list[tuple[str, str]], spare: int) -> list[tuple[str, str]]:
    """A blank row above the heading and one below it, as far as ``spare`` goes."""
    at = next((i for i, (key, _) in enumerate(rows) if key == HEAD_ROW), 0)
    if not at or spare < 1:
        return rows
    below = [(GAP_BELOW, "")] if spare > 1 else []
    return [*rows[:at], (GAP_ABOVE, ""), rows[at], *below, *rows[at + 1 :]]
