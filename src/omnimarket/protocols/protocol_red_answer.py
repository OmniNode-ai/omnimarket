# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""DI boundary used by the two repair-line readers of a watcher record."""

from typing import Any, Protocol, cast


class ProtocolRedAnswer(Protocol):
    def red_answered_by_later_pending(
        self, red_end: str, pending_starts: tuple[str, ...]
    ) -> bool: ...


#: The key the container holds the decision under. Strict typing refuses a bare Protocol class where
#: ``type[T]`` is asked, so the key is declared as that type once, here.
RED_ANSWER: type[ProtocolRedAnswer] = cast("Any", ProtocolRedAnswer)
