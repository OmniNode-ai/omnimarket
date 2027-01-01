# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What /config says about a provider and the cloud (OMN-28737)."""

from __future__ import annotations

import asyncio
import logging
import textwrap
from collections.abc import Awaitable, Callable, Collection, Sequence

from pydantic import SecretStr
from rich.text import Text

from omnimarket.models.cloud_provider_sync.model_cloud_key_offer import (
    ModelCloudProviderPlace,
    ModelCloudProviderPlaces,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_add_models import (
    ModelSetupCloudKey,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    ModelSetupPickerProvider,
)
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import _say

__all__ = [
    "HandlerSetupCloudPlaces",
    "cloud_details",
    "cloud_only",
    "cloud_status",
    "read_cloud_places",
    "tested_and_offered",
]


_LOG = logging.getLogger(__name__)


def _of(
    places: ModelCloudProviderPlaces, provider: str
) -> ModelCloudProviderPlace | None:
    return next((row for row in places.places if row.provider == provider), None)


def _start(words: str) -> str:
    return words[:1].upper() + words[1:]


class HandlerSetupCloudPlaces:
    """The lines under a provider's Details."""

    def handle(
        self, places: ModelCloudProviderPlaces, provider: str, *, hosted: bool
    ) -> tuple[str, ...]:
        """Nothing for a server that a person runs: the cloud takes no address. Without
        the list only the reason is said, never that a provider is only here."""
        row = _of(places, provider)
        if row is None or not hosted:
            return ()
        if row.in_cloud is None:
            return (places.note,) if places.note else ()
        lines = [_start(row.place) + "."]
        if row.here and not row.in_cloud and places.account_told:
            lines.append(
                _say("config_cloud_offer", command=places.command, provider=provider)
            )
        elif row.in_cloud and not row.here:
            lines.append(_say("config_cloud_there"))
        if row.differs:
            lines.append(row.differs)
        if row.in_cloud and places.note:
            lines.append(places.note)
        return (*lines, _say("config_cloud_all", command=places.command))


def cloud_details(text: Text, lines: Sequence[str], *, width: int = 50) -> Text:
    """``text``, the Details of a provider, with what is known of it in the cloud."""
    if lines:
        text.append(f"\n\n{_say('config_cloud')}", style=style("muted"))
    for line in lines:
        text.append("\n" + "\n".join(textwrap.wrap(line, width=max(width, 8))))
    return text


def cloud_only(
    places: ModelCloudProviderPlaces, shown: Collection[str]
) -> list[ModelSetupPickerProvider]:
    """The providers that only the cloud has and that the list does not show yet."""
    return [
        ModelSetupPickerProvider(provider=row.provider, label=row.label)
        for row in places.places
        if row.in_cloud and not row.here and row.provider not in shown
    ]


def cloud_status(places: ModelCloudProviderPlaces, provider: str) -> str:
    """The status of a provider that is not set up here: "Only in cloud dev"."""
    row = _of(places, provider)
    if row is None or row.here or not row.in_cloud:
        return ""
    return _start(row.place.partition(" [")[0])


async def read_cloud_places(
    read: Callable[[tuple[str, ...]], ModelCloudProviderPlaces], here: Sequence[str]
) -> ModelCloudProviderPlaces:
    """The list, read beside the page: it shows meanwhile. A read that breaks must not close
    the page; each provider of ``here`` says that the cloud is not known."""
    try:
        return await asyncio.to_thread(read, tuple(here))
    except Exception as error:
        _LOG.warning("the cloud's list was not read: %s", type(error).__name__)
        unknown = (
            ModelCloudProviderPlace(
                provider=provider, label=provider, place="", here=True, in_cloud=None
            )
            for provider in here
        )
        return ModelCloudProviderPlaces(
            places=tuple(unknown), note=_say("config_cloud_unknown")
        )


async def tested_and_offered(
    app: OnexApp,
    places: Callable[[], Awaitable[ModelCloudProviderPlaces]],
    provider: str,
    saved_key: Callable[[str], tuple[SecretStr, tuple[str, ...]] | None],
    progress: Callable[[str], None],
    on_its_way: Callable[[bool], None],
) -> Text:
    """Test each model of ``provider``; then a key that is only here is offered for the
    cloud too, once, when it passed. ``places`` is asked after the test: before it, the
    page may not have the cloud's list yet. ``on_its_way`` hears when a yes begins the save."""
    said = await app.test_provider(provider, every=True)
    row = _of(await places(), provider)
    if row is None or row.in_cloud is not False:
        return said
    saved = await asyncio.to_thread(saved_key, provider)
    if saved is None:
        return said
    key, models = saved
    offered = ModelSetupCloudKey(
        provider=provider, label=row.label, models=models, key=key
    )
    lines = await app.offer_in_cloud((offered,), progress, on_its_way)
    return Text("\n").join([said, *lines])
