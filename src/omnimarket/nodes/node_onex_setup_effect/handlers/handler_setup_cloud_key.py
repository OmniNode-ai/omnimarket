# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Offer a provider's key that passed its test for cloud tasks too, and send it on a yes
through node_cloud_provider_sync_effect (OMN-27629 AC16, OMN-28737)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Final, Protocol

from pydantic import SecretStr
from rich.text import Text

from omnimarket.models.cloud_provider_sync.enum_cloud_sync import (
    CLOUD_ANSWERS,
    EnumCloudSyncStatus,
    EnumCloudSyncWhy,
)
from omnimarket.models.cloud_provider_sync.model_cloud_key_offer import (
    ModelCloudKeyOfferRequest,
)
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_KEPT_OUT,
    CLOUD_SIGN_IN_FIRST,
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

if TYPE_CHECKING:  # that package pulls in the inference stack, so not at the start
    from omnimarket.nodes.node_cloud_provider_sync_effect.protocols.protocol_cloud_key_offers import (
        ProtocolCloudKeyOffers,
    )

__all__ = [
    "HandlerSetupCloudKey",
    "ProtocolSayEnd",
    "first_step",
    "what_first",
]

#: The log of the onex TUI, which these lines belong to.
_LOG = logging.getLogger("omnimarket.nodes.node_onex_setup_effect.cli_tui")

#: The code in front of a provider's refusal, as in "PROVIDER_BILLING (HTTP 402): ".
_CODE: Final = re.compile(r"^[A-Z][A-Z_]+ \([^)]*\): ")
#: Another window changed what the box named, so nothing was sent.
_ASK_AGAIN: Final = frozenset(
    {
        EnumCloudSyncWhy.NO_YES,
        EnumCloudSyncWhy.SIGNED_OUT,
        EnumCloudSyncWhy.NO_CLOUD_KEY,
        EnumCloudSyncWhy.OTHER_ENVIRONMENT,
        EnumCloudSyncWhy.KEPT_HERE,
    }
)
#: The longest reason that leaves room for its sentence on the page at 80 columns.
_REASON_CHARS: Final = 60


class ProtocolSayEnd(Protocol):
    """Says how one key's step ended, over whatever is open."""

    def __call__(self, line: Text, *, ok: bool) -> None:
        """Show it."""
        raise NotImplementedError


class HandlerSetupCloudKey:
    """Nothing is sent without a yes, or when cloud work could not start here. A yes is
    for the environment, the account and the replaced key that the box named: when another
    window has changed one of them, nothing is sent and the box asks again. A key that
    was answered about, here or by `onex models cloud add`, is not asked about again.

    The keys are saved on this computer before this, so nothing that goes wrong here may
    say otherwise. A key goes into the body of one request, and into no log."""

    async def handle(
        self,
        request: ModelSetupCloudKeys,
        offers: Callable[[], ProtocolCloudKeyOffers],
        ask: Callable[[Mapping[str, str]], Awaitable[bool]],
        say_end: ProtocolSayEnd,
        progress: Callable[[str], None] | None,
        on_its_way: Callable[[bool], None] | None = None,
    ) -> tuple[Text, ...]:
        """What the page says of it, each line once. ``ask`` is the box, and gets its words.
        ``on_its_way`` hears True right after a yes, from when on nothing may stop this, and
        False when nothing was sent and the box will ask again."""
        said: list[Text] = []
        for key in request.keys:
            line = await self._offer(key, offers, ask, say_end, progress, on_its_way)
            if line is not None and line not in said:
                said.append(line)
        return tuple(said)

    async def _offer(
        self,
        key: ModelSetupCloudKey,
        offers: Callable[[], ProtocolCloudKeyOffers],
        ask: Callable[[Mapping[str, str]], Awaitable[bool]],
        say_end: ProtocolSayEnd,
        progress: Callable[[str], None] | None,
        on_its_way: Callable[[bool], None] | None,
    ) -> Text | None:
        asked = ModelCloudKeyOfferRequest(
            provider=key.provider,
            models=key.models,
            key=SecretStr(key.key.get_secret_value().strip()),
        )
        leaving = False
        try:
            while True:
                why = cloud_blocker()
                if why == CLOUD_KEPT_OUT:  # the person's own rule: nothing to offer
                    return None
                if why is not None:
                    return _first(why)
                if progress is not None:
                    progress(say("in_cloud_reading", provider=key.label))
                offer = await asyncio.to_thread(lambda: offers().handle(asked))
                unread = offer.why
                if unread is EnumCloudSyncWhy.TURNED_OFF or offer.answered:
                    return None
                # Nobody knows whose key would be replaced, or who would get this one.
                if unread in CLOUD_ANSWERS:
                    words = say(
                        "in_cloud_unread" if offer.listed.why else "in_cloud_unnamed",
                        provider=key.label,
                        reason=_reason(unread, ""),
                    )
                    return _end(words, say_end, ok=False)
                if unread is not None:
                    return _first(cloud_blocker())
                box = {"question": offer.question, "facts": " ".join(offer.facts)}
                if not await ask(box):
                    try:
                        await asyncio.to_thread(offers().decline, offer)
                    except Exception as error:  # a no needs no word: nothing was sent
                        _LOG.warning("a no was not kept: %s", type(error).__name__)
                    return None
                why = cloud_blocker()
                if why is not None:  # signed out while the box was open
                    return _first(why)
                if on_its_way is not None:
                    on_its_way(True)
                if progress is not None:
                    progress(say("in_cloud_sending", provider=key.label))
                leaving = True
                ended = await asyncio.to_thread(
                    lambda agreed: offers().accept(agreed), offer
                )
                # What the box named has changed: the yes was for something else.
                if ended.why not in _ASK_AGAIN:
                    break
                leaving = False
                if on_its_way is not None:
                    on_its_way(False)
        except Exception as error:
            _LOG.warning("the cloud offer failed: %s", type(error).__name__)
            if leaving:  # it may be there: only the cloud's own no is a no
                return _end(_lost(key.label, None), say_end, ok=False)
            reason = say("in_cloud_problem")
            words = say("in_cloud_refused", provider=key.label, reason=reason)
            return _end(words, say_end, ok=False)
        if ended.status is EnumCloudSyncStatus.DONE:
            words = say("in_cloud_done", provider=key.label)
            return _end(words, say_end, ok=True)
        _LOG.warning("the cloud did not take a key: %s %s", ended.why, ended.detail)
        if ended.status is EnumCloudSyncStatus.NOT_KNOWN:
            return _end(_lost(key.label, ended.why), say_end, ok=False)
        reason = _reason(ended.why, ended.detail)
        words = say("in_cloud_refused", provider=key.label, reason=reason)
        return _end(words, say_end, ok=False)


def what_first(why: str | None) -> str:
    """What a person does before a key can go to the cloud, for what ``cloud_blocker`` says."""
    if why is None or why == CLOUD_SIGN_IN_FIRST:
        return say("in_cloud_sign_in")
    return say(why, where=_cloud_name())


def first_step() -> str:
    """What this person does first now."""
    return what_first(cloud_blocker())


def _first(why: str | None) -> Text:
    return Text(what_first(why), style("muted"))


def _lost(label: str, why: EnumCloudSyncWhy | None) -> str:
    """The key went out, and nobody here knows if it is stored."""
    silent = why is EnumCloudSyncWhy.NO_ANSWER
    return say("in_cloud_lost" if silent else "in_cloud_unfinished", provider=label)


def _end(words: str, say_end: ProtocolSayEnd, *, ok: bool) -> Text:
    """Say how it ended, and give the line back for the page."""
    glyphs = tui_design().glyphs
    # A reason that was cut ends in its own mark.
    cut = tui_design().drawing.ellipsis
    words = words.replace(f"{cut}.", cut)
    line = (
        Text(f"{glyphs.done} {words}", style("success"))
        if ok
        else Text(f"{glyphs.failed} {words}", style("error"))
    )
    say_end(line, ok=ok)
    return line


def _cloud_name() -> str:
    """The cloud's name for people: DEV or STAGING off prod, OmniNode on prod."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
        badge_for,
    )

    return badge_for(run_environment()[0]) or "OmniNode"


def _reason(why: EnumCloudSyncWhy | None, detail: str) -> str:
    """Why the cloud did not take a key, or did not show its list, in a few words."""
    # Read here: the module is part of the TUI, which imports this one.
    from omnimarket.nodes.node_onex_setup_effect.tui_base import plain_reason

    if why is EnumCloudSyncWhy.CLOUD_KEY_REFUSED:
        return say("in_cloud_key_rejected", where=_cloud_name())
    if why is EnumCloudSyncWhy.NO_ANSWER:
        return say("in_cloud_no_answer")
    if why is EnumCloudSyncWhy.ACCOUNT_NOT_TOLD:
        return say("in_cloud_not_told")
    said = plain_reason(_CODE.sub("", detail), _REASON_CHARS) if detail else ""
    return said.rstrip(".") or say("in_cloud_problem")
