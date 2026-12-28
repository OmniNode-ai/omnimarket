# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Offer a provider's key that passed its test for cloud tasks too, and send it on a yes
with `onex secret register-tenant-key` (OMN-27629 AC16)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Final, Protocol

from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_KEPT_OUT,
    cloud_blocker,
)
from omnimarket.nodes.node_onex_setup_effect.cli_shell import say
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_add_models import (
    ModelSetupCloudKey,
    ModelSetupCloudKeys,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

__all__ = ["HandlerSetupCloudKey", "ProtocolCommandCapture", "ProtocolSayEnd"]

#: The log of the onex TUI, which these lines belong to.
_LOG = logging.getLogger("omnimarket.nodes.node_onex_setup_effect.cli_tui")

#: What `onex secret register-tenant-key` puts around the gateway's own reason.
_KEY_REFUSED: Final = "the gateway refused the key: "
_NOTHING_STORED: Final = ". Nothing was stored."
#: The longest reason that leaves room for its sentence on the page at 80 columns.
_REASON_CHARS: Final = 60


class ProtocolCommandCapture(Protocol):
    """Runs one onex command and returns its exit code, output and errors."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        """The exit code, stdout and stderr."""
        raise NotImplementedError


class ProtocolSayEnd(Protocol):
    """Says how one key's step ended, over whatever is open."""

    def __call__(self, line: Text, *, ok: bool) -> None:
        """Show it."""
        raise NotImplementedError


class HandlerSetupCloudKey:
    """Nothing is sent without a yes, or when cloud work could not start here.

    The keys are saved on this computer before this, so nothing that goes wrong here may
    say otherwise. A key goes on stdin, never on the command line, and into no log."""

    async def handle(
        self,
        request: ModelSetupCloudKeys,
        runner: ProtocolCommandCapture,
        ask: Callable[[str], Awaitable[bool]],
        say_end: ProtocolSayEnd,
        progress: Callable[[str], None] | None,
    ) -> tuple[Text, ...]:
        """What the page says of it, each line once. ``ask`` is the box."""
        said: list[Text] = []
        for key in request.keys:
            line = await self._offer(key, request.where, runner, ask, say_end, progress)
            if line is not None and line not in said:
                said.append(line)
        return tuple(said)

    async def _offer(
        self,
        key: ModelSetupCloudKey,
        where: str,
        runner: ProtocolCommandCapture,
        ask: Callable[[str], Awaitable[bool]],
        say_end: ProtocolSayEnd,
        progress: Callable[[str], None] | None,
    ) -> Text | None:
        sign_in = Text(say("in_cloud_sign_in"), style("muted"))
        try:
            why = cloud_blocker()
            if why == CLOUD_KEPT_OUT:  # the person's own rule: nothing to offer
                return None
            if why is not None:
                return sign_in
            if not await ask(key.label):
                return None
            if cloud_blocker() is not None:  # signed out while the box was open
                return sign_in
            if progress is not None:
                progress(say("in_cloud_sending", provider=key.label))
            reason = await self._send(key, where, runner)
        except Exception as error:
            _LOG.warning("the cloud offer failed: %s", type(error).__name__)
            reason = say("in_cloud_problem")
        glyphs = tui_design().glyphs
        if reason is None:
            done = say("in_cloud_done", provider=key.label)
            line = Text(f"{glyphs.done} {done}", style("success"))
        else:
            refused = say("in_cloud_refused", provider=key.label, reason=reason)
            # A reason that was cut ends in its own mark.
            cut = tui_design().drawing.ellipsis
            refused = refused.replace(f"{cut}.", cut)
            line = Text(f"{glyphs.failed} {refused}", style("error"))
        say_end(line, ok=reason is None)
        return line

    async def _send(
        self, key: ModelSetupCloudKey, where: str, runner: ProtocolCommandCapture
    ) -> str | None:
        """None once the cloud has it, else why not, without the key."""
        value = key.key.get_secret_value().strip()
        named = (part for model in key.models for part in ("--model", model))
        code, out, err = await runner.capture(
            ("secret", "register-tenant-key", key.provider, *named), stdin=value + "\n"
        )
        if not code:
            return None
        heard = f"{out}\n{err}".replace(value, "[key]").strip()
        _LOG.warning("onex secret register-tenant-key ended with %s: %s", code, heard)
        return _refusal(heard, where)


def _refusal(said: str, where: str) -> str:
    """Why the cloud did not take a key, in a few words, from what the command said."""
    # Read here: the module is part of the TUI, which imports this one.
    from omnimarket.nodes.node_onex_setup_effect.tui_base import plain_reason

    if "did not accept this sign-in" in said:
        return say("in_cloud_key_rejected", where=where)
    if "could not be reached" in said:
        return say("in_cloud_no_answer")
    _, found, reason = said.partition(_KEY_REFUSED)
    reason = reason.partition(_NOTHING_STORED)[0]
    if not found or reason.startswith("HTTP "):  # a status says nothing to a person
        return say("in_cloud_problem")
    return plain_reason(reason, _REASON_CHARS).rstrip(".") or say("in_cloud_problem")
