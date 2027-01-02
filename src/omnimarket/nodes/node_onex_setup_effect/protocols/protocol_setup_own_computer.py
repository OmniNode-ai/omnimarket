# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the pages of the onex TUI ask of the connection of this computer (OMN-28703).

``OnexApp`` names this and not the handler: the handler is built on ``OnexApp`` and its pages,
so naming it there would be an import cycle.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from rich.text import Text
from textual.screen import ModalScreen


class ProtocolSetupOwnComputer(Protocol):
    """What n does on a row of your own model server, and what the row says."""

    def watch(
        self,
        page: ModalScreen[Any],
        show: Callable[[], None],
        show_all: Callable[[], None],
    ) -> None:
        """Keep the row and the page up to date for as long as ``page`` is open."""
        ...

    def press(self, provider: str | None, page: ModalScreen[Any]) -> None:
        """n on the row of ``provider``."""
        ...

    def offers(self, provider: str | None) -> bool:
        """Whether n connects or disconnects on this provider's row."""
        ...

    def hint(self, provider: str, yours: bool) -> str:
        """The words key of the row's bottom line."""
        ...

    def with_state(self, provider: str, details: Text) -> Text:
        """The row's Details, with the state of the connection under them."""
        ...

    async def close(self) -> None:
        """Disconnect what this onex connected."""
        ...
