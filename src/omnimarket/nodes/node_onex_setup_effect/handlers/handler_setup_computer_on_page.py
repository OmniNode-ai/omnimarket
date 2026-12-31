# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shows the one sentence of "On your computer" before the first list of this computer leaves
for an account's web page (OMN-28737 AC10). The terminal shows the same sentence."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

__all__ = ["HandlerSetupComputerOnPage", "ProtocolFirstList"]

#: The log of the onex TUI, which this line belongs to.
_LOG = logging.getLogger("omnimarket.nodes.node_onex_setup_effect.cli_tui")


class ProtocolFirstList(Protocol):
    """Sends the first list of this computer, when the account has none yet."""

    def __call__(self, tell: Callable[[str], None]) -> object:
        """``tell`` returns when a person read the sentence, and raises when nobody did:
        then nothing may leave."""
        raise NotImplementedError


class _NotReadError(Exception):
    """The box was closed without OK."""


class HandlerSetupComputerOnPage:
    """One box at a time. After OK the list leaves in the background: the page that is
    open does not wait for the cloud, and a list that did not arrive changes nothing on it."""

    def __init__(self) -> None:
        self._sending: asyncio.Task[object] | None = None

    async def handle(
        self,
        first_list: ProtocolFirstList | None,
        read: Callable[[str], Awaitable[bool]],
    ) -> None:
        """Returns when the box was answered, or when there is nothing to say. ``read`` is
        the box; it is True after OK."""
        if first_list is None or (self._sending and not self._sending.done()):
            return
        loop = asyncio.get_running_loop()
        answered = asyncio.Event()

        async def show(sentence: str) -> bool:
            try:
                return await read(sentence)
            finally:
                answered.set()

        def tell(sentence: str) -> None:
            if not asyncio.run_coroutine_threadsafe(show(sentence), loop).result():
                raise _NotReadError

        self._sending = asyncio.create_task(asyncio.to_thread(first_list, tell))
        self._sending.add_done_callback(_ended)
        waiting = asyncio.create_task(answered.wait())
        try:
            await asyncio.wait(
                (self._sending, waiting), return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            waiting.cancel()


def _ended(sending: asyncio.Task[object]) -> None:
    if sending.cancelled():
        return
    error = sending.exception()
    if error is not None and not isinstance(error, _NotReadError):
        # The kind only: the words of an error may name what no log may hold.
        _LOG.warning("the list of this computer failed: %s", type(error).__name__)
