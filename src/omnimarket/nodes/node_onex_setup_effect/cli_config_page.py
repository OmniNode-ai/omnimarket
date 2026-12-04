# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The words of the Config page's rows and Details panel (OMN-26620 AC26, D+ page 02)."""

from __future__ import annotations

import ipaddress
import textwrap
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import keys_line

Say = Callable[..., str]
Style = Callable[[str], str]


@dataclass(frozen=True)
class GivenModel:
    """A model a provider gives, and how its last test went."""

    name: str
    status: str
    reason: str | None = None


def places_served(urls: Sequence[str | None]) -> tuple[str, ...]:
    """The computers the model servers at ``urls`` run on, first seen first.

    "" is this computer, which only no address or a loopback one names; any
    other is the address's host.
    """
    seen: dict[str, None] = {}
    for url in urls:
        host = urlparse(url if "//" in url else f"//{url}").hostname if url else None
        if host == "localhost":
            host = None
        elif host:
            try:
                if ipaddress.ip_address(host).is_loopback:
                    host = None
            except ValueError:
                pass  # a name, not an address: another computer's
        seen[host or ""] = None
    return tuple(seen)


def where_words(urls: Sequence[str | None], key: str, say: Say) -> str:
    """``key``'s sentence for this computer, ``key_host`` for one other and
    ``key_hosts`` for more than one place."""
    places = places_served(urls)
    if len(places) > 1:
        return say(f"{key}_hosts", count=len(places))
    if places and places[0]:
        return say(f"{key}_host", host=places[0])
    return say(key)


def provider_state(statuses: Sequence[str], hosted: bool) -> tuple[str, str, str]:
    if statuses:
        if all(s == "failed" for s in statuses):
            return ("\u25cf", "config_not_working", "error")
        if all(s == "untested" for s in statuses):
            return ("\u25cb", "config_not_tested", "warning")
    word = "config_key_saved" if hosted else "config_this_computer"
    return ("\u25cf", word, "success")


def model_state(model: GivenModel) -> tuple[str, str, str]:
    if model.status == "ready":
        return ("\u25cf", "config_ready", "success")
    if model.status == "failed":
        reason = (model.reason or "").lower()
        if "key" in reason and "refus" in reason:
            return ("\u25cf", "config_key_refused", "error")
        return ("\u25cf", "config_not_working", "error")
    return ("\u25cb", "config_not_tested", "warning")


#: The widest a fault sentence runs before it wraps in the Details.
_FAULT_WIDTH = 40
#: The cells a Details label takes, its value after them.
_LABEL = 12


#: The ellipsis between a key's start and its last four characters.
_GAP = "\u2026"


def key_hint(value: str) -> str:
    """A key as the Details panel may show it: its start up to the last dash
    in its first ten characters, and its last four (``sk-or-v1-\u2026a1b2``);
    never more. A key too short to hide shows only the ellipsis."""
    if len(value) < 12:
        return _GAP
    cut = value[:10].rfind("-")
    start = value[: cut + 1] if cut >= 0 else ""
    return f"{start}{_GAP}{value[-4:]}"


async def read_keys(
    providers: Sequence[str], onex_home: Path
) -> tuple[bool, dict[str, str]]:
    """Whether this machine keeps the keys itself, and each provider's key as
    :func:`key_hint` shows it. A key that cannot be read is left out; the
    panel then says it is hidden."""
    # Imported here: the store is needed only when Config opens (OMN-26615).
    from omnimarket.enums.enum_secret_source import EnumSecretSource
    from omnimarket.models.secret_store.model_secret_resolution_error import (
        SecretStoreRefusedError,
    )
    from omnimarket.nodes.node_secret_store_effect.handlers.delegation_key_store import (
        NodeSecretStore,
    )

    store = NodeSecretStore(onex_home=onex_home)
    hints: dict[str, str] = {}
    for provider in providers:
        try:
            value = await store.get_secret(f"llm.{provider}.api_key")
        except (SecretStoreRefusedError, OSError):
            continue
        if value:
            hints[provider] = key_hint(value)
    return store.source is EnumSecretSource.LOCAL_STORE, hints


def details(
    label: str,
    models: Sequence[GivenModel],
    *,
    hosted: bool,
    added: bool,
    last_check: str | None,
    address: str | None,
    servers: Sequence[str | None] = (),
    say: Say,
    style: Style,
    compact: bool = False,
    stored_here: bool = True,
    shown_key: str | None = None,
) -> Text:
    """The Details panel of one provider; ``compact`` leaves out the spacing."""
    text = Text()

    def line(*parts: tuple[str, str]) -> None:
        if compact and not parts:
            return
        for words, role in parts:
            text.append(words, style=style(role))
        text.append("\n")

    def fact(name: str, value: str) -> None:
        line((say(name).ljust(_LABEL), "muted"), (value, "foreground"))

    def more(value: str) -> None:
        """A fact's second line, under its value."""
        line((" " * _LABEL + value, "muted"))

    line((label, "foreground"))
    text.stylize("bold")
    line()
    if not added:
        line(("\u25cb " + say("config_not_added_line"), "muted"))
        line()
        line((say("config_add_it"), "foreground"))
    else:
        glyph, word, role = provider_state([m.status for m in models], hosted)
        if word == "config_not_working":
            line((glyph + " ", role), (say(word), role))
        else:
            said = (
                say("config_saved_line")
                if hosted
                else where_words(servers, "config_local_line", say)
            )
            line((glyph + " ", role), (said, "foreground"))
        for model in models:
            if model.status != "failed":
                continue
            refused = model_state(model)[1] == "config_key_refused"
            name = "config_one_refuses" if refused else "config_one_fails"
            short = model.name.rsplit("/", 1)[-1]
            # Wrapped here, so a long line keeps its indent.
            for part in textwrap.wrap(say(name, model=short), width=_FAULT_WIDTH):
                line(("  " + part, "foreground"))
            if model.reason:
                line(("  " + model.reason, "muted"))
        line()
        fact("config_last_check", last_check or say("config_not_measured"))
        if hosted:
            if stored_here:
                fact("config_stored", say("config_stored_here"))
                more(say("config_stored_here_note"))
            else:
                fact("config_stored", say("config_stored_team"))
            fact("config_sent_to", label)
            more(say("config_sent_when"))
            fact("config_key", shown_key or say("config_hidden"))
        elif address:
            fact("config_address", address)
            host = urlparse(address).hostname or address
            fact("config_sent_to", say("config_sent_server", host=host))
        line()
        line((say("config_models_given"), "muted"))
        line()
        width = max((len(m.name) for m in models), default=0) + 4
        for model in models:
            glyph, word, role = model_state(model)
            line(
                (glyph + " ", role),
                (model.name.ljust(width), "foreground"),
                (say(word), "muted"),
            )
        line()
        text.append_text(keys_line(say("config_keys"), say=say, style=style))
        text.append("\n")
    text.rstrip()
    return text
