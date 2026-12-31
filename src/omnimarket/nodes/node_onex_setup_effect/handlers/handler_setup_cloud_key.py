# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Offer a provider's key that passed its test for cloud tasks too, and send it on a yes
with `onex secret register-tenant-key` (OMN-27629 AC16)."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Final, Protocol

from omnibase_core.cli.cli_user_config import user_config_path
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_KEPT_OUT,
    cloud_blocker,
    run_environment,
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
#: How the command says that the key would go to another cloud or team now.
_ANOTHER_CLOUD: Final = "the cloud set up on this computer has changed"
_NOTHING_STORED: Final = ". Nothing was stored."
#: How the command says that the key may be saved, and the page's words for it: the
#: answer was lost after the key went out, or the cloud could not finish.
_MAYBE_SAVED: Final = {
    "so the key may or may not be saved": "in_cloud_lost",
    "so it may or may not be saved": "in_cloud_unfinished",
}
#: The code in front of a provider's refusal, as in "PROVIDER_BILLING (HTTP 402): ".
_CODE: Final = re.compile(r"^[A-Z][A-Z_]+ \([^)]*\): ")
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
    """Nothing is sent without a yes, or when cloud work could not start here. A yes is
    for the cloud and the team that were set up when the box opened: when another window
    has changed one of them, nothing is sent and the box asks again.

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
            line = await self._offer(key, runner, ask, say_end, progress)
            if line is not None and line not in said:
                said.append(line)
        return tuple(said)

    async def _offer(
        self,
        key: ModelSetupCloudKey,
        runner: ProtocolCommandCapture,
        ask: Callable[[str], Awaitable[bool]],
        say_end: ProtocolSayEnd,
        progress: Callable[[str], None] | None,
    ) -> Text | None:
        sign_in = Text(say("in_cloud_sign_in"), style("muted"))
        try:
            while True:
                why = cloud_blocker()
                if why == CLOUD_KEPT_OUT:  # the person's own rule: nothing to offer
                    return None
                if why is not None:
                    return sign_in
                cloud, where = _stored_cloud(), _cloud_name()
                if not await ask(key.label):
                    return None
                if cloud_blocker() is not None:  # signed out while the box was open
                    return sign_in
                if progress is not None:
                    progress(say("in_cloud_sending", provider=key.label))
                refused = await self._send(key, cloud, runner)
                if refused is None or _ANOTHER_CLOUD not in refused:
                    break
            maybe = next(
                (_MAYBE_SAVED[s] for s in _MAYBE_SAVED if s in (refused or "")), ""
            )
            reason = None if refused is None else _refusal(refused, where)
        except Exception as error:
            _LOG.warning("the cloud offer failed: %s", type(error).__name__)
            maybe, reason = "", say("in_cloud_problem")
        glyphs = tui_design().glyphs
        if reason is None:
            done = say("in_cloud_done", provider=key.label)
            line = Text(f"{glyphs.done} {done}", style("success"))
        elif maybe:
            words = say(maybe, provider=key.label)
            line = Text(f"{glyphs.failed} {words}", style("error"))
        else:
            words = say("in_cloud_refused", provider=key.label, reason=reason)
            # A reason that was cut ends in its own mark.
            cut = tui_design().drawing.ellipsis
            words = words.replace(f"{cut}.", cut)
            line = Text(f"{glyphs.failed} {words}", style("error"))
        say_end(line, ok=reason is None)
        return line

    async def _send(
        self,
        key: ModelSetupCloudKey,
        cloud: tuple[str, str],
        runner: ProtocolCommandCapture,
    ) -> str | None:
        """None once ``cloud`` has it, else what the command said, without the key. The
        command itself compares: it starts slowly, and reads where to send only then."""
        value = key.key.get_secret_value().strip()
        named = (part for model in key.models for part in ("--model", model))
        code, out, err = await runner.capture(
            (
                "secret",
                "register-tenant-key",
                key.provider,
                "--expect-cloud",
                *cloud,
                *named,
            ),
            stdin=value + "\n",
        )
        if not code:
            return None
        heard = f"{out}\n{err}".replace(value, "[key]").strip()
        _LOG.warning("onex secret register-tenant-key ended with %s: %s", code, heard)
        return heard


def _stored_cloud() -> tuple[str, str]:
    """The gateway and team a key would go to now."""
    stored = StoreGatewayCredential(
        onex_home=user_config_path().parent
    ).load_read_credential()
    return stored.base_url, stored.tenant_slug


def _cloud_name() -> str:
    """The cloud's name for people: DEV or STAGING off prod, OmniNode on prod."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
        badge_for,
    )

    return badge_for(run_environment()[0]) or "OmniNode"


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
    reason = _CODE.sub("", reason)
    return plain_reason(reason, _REASON_CHARS).rstrip(".") or say("in_cloud_problem")
