# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The words of the Providers page's rows and Details panel (OMN-26620 AC26, AC68)."""

from __future__ import annotations

import ipaddress
import re
import textwrap
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from rich.text import Text

from omnimarket.handlers.routing.openrouter_routers import FREE_ROUTER
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import keys_line
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

_DOT = tui_design().glyphs.dot_on
_DOT_AND_SPACE = f"{_DOT} "
#: The ellipsis between a key's start and its last four characters.
_GAP = tui_design().drawing.ellipsis
_BETWEEN = tui_design().footer.separator

Say = Callable[..., str]
Style = Callable[[str], str]


@dataclass(frozen=True)
class GivenModel:
    """A model a provider gives, and how its last test went.

    ``name`` is the full model id. ``label`` is the provider's own name for it,
    when it gives one (OMN-26620 AC110); ``router`` marks one of OpenRouter's
    routers and ``answered_by`` names the model that answered it last (AC111).
    """

    name: str
    status: str
    reason: str | None = None
    label: str | None = None
    router: bool = False
    answered_by: str | None = None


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


#: What a failed test's recorded cause is, first match first: the cause is the
#: CLI's raw text, which never reaches the screen (OMN-26620 AC66, AC68).
_CAUSES = (
    (
        "key",
        r"key\b.*refus|refus\w*\b.*\bkey\b|\b401\b|unauthori[sz]ed|credential_refus"
        r"|credential_rejected|auth(entication)?_(failed|error)"
        r"|(invalid|incorrect)[ _-]+(x[ _-])?api[ _-]?key",
    ),
    ("credit", r"quota|credit|\b402\b|payment"),
    ("busy", r"\b429\b|rate.?limit|throttl"),
    ("slow", r"timed? ?out"),
    ("unreached", r"connection (refused|error|reset)|could not connect|unreachable"),
    ("missing", r"\b404\b|not found|no such model"),
    ("refused", r"refus|\bhttp [45]\d\d\b"),
)


def _cause(reason: str | None) -> str:
    said = (reason or "").lower()
    return next((name for name, found in _CAUSES if re.search(found, said)), "unknown")


def why(reason: str | None, hosted: bool, say: Say) -> str | None:
    """A failed test's cause as a plain sentence; None for a refused key."""
    cause = _cause(reason)
    if cause == "key":
        return None
    if cause == "refused" and not hosted:
        cause = "server_refused"
    return say(f"config_why_{cause}")


def model_state(model: GivenModel) -> tuple[str, str, str]:
    """A model's _DOT, the words key of its status and its colour."""
    if model.status == "ready":
        return (_DOT, "config_ready", "success")
    if model.status == "failed":
        if _cause(model.reason) == "key":
            return (_DOT, "config_key_refused", "error")
        return (_DOT, "config_not_working", "error")
    return (_DOT, "config_not_tested", "warning")


def provider_state(models: Sequence[GivenModel], say: Say) -> tuple[str, str]:
    """A provider's one status, worked out from its models, and its colour: a
    failure outranks an untested model, and a key every model's test was
    refused for is said as that."""
    states = [model_state(model) for model in models]
    failed = [word for _, word, role in states if role == "error"]
    untested = sum(role == "warning" for _, _, role in states)
    if failed:
        if len(failed) == len(states) and set(failed) == {"config_key_refused"}:
            return say("config_key_refused"), "error"
        said = say("config_n_not_working", count=len(failed), total=len(states))
        return said, "error"
    if untested:
        said = say("config_n_not_tested", count=untested, total=len(states))
        return said, "warning"
    return say("config_ready"), "success"


def titles(models: Sequence[GivenModel]) -> list[str]:
    """Each model by its provider's own name, else by its full id; never a cut
    id (OMN-26620 AC110: "free" was OpenRouter's Free Models Router)."""
    return [model.label or model.name for model in models]


def id_lines(model_id: str, width: int) -> list[str]:
    """A full model id on lines of ``width`` cells: it has no spaces, so it
    breaks where the line ends, never at a hyphen, and nothing is cut."""
    return textwrap.wrap(model_id, width=max(width, 8), break_on_hyphens=False) or [
        model_id
    ]


#: The width the Details are wrapped to before the panel has been laid out.
_WIDTH = 50
#: The cells a Details label takes, its value after them.
_LABEL = 12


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


def found_details(
    name: str,
    address: str,
    models: Sequence[str],
    *,
    say: Say,
    style: Style,
    width: int = _WIDTH,
) -> Text:
    """The Details of a model server that answers on this computer, before a model is
    added from it (AC190): what it is, its address and the models it has."""
    text = Text()

    def said(words: str, role: str) -> None:
        text.append(words + "\n", style=style(role))

    about = say("config_here_about" if models else "config_here_empty", server=name)
    said("\n".join(textwrap.wrap(about, width=width)) + "\n", "foreground")
    text.append(say("config_address").ljust(_LABEL), style=style("muted"))
    said(address, "foreground")
    if models:
        said("\n" + say("config_models_title"), "muted")
    for model in models:
        said("\n".join(id_lines(model, width)), "foreground")
    text.rstrip()
    return text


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
    width: int = _WIDTH,
    stored_here: bool = True,
    shown_key: str | None = None,
    hint: str = "",
    host: str | None = None,
) -> Text:
    """The Details panel of one provider, wrapped to ``width`` so a long line
    keeps its indent and nothing is cut; its name is the panel's title."""
    text = Text()

    def line(*parts: tuple[str, str]) -> None:
        for words, role in parts:
            text.append(words, style=style(role))
        text.append("\n")

    def wrapped(words: str, indent: int, role: str) -> None:
        for part in textwrap.wrap(words, width=max(width - indent, 8)):
            line((" " * indent + part, role))

    def fact(name: str, value: str) -> None:
        parts = textwrap.wrap(value, width=max(width - _LABEL, 8)) or [""]
        line((say(name).ljust(_LABEL), "muted"), (parts[0], "foreground"))
        for part in parts[1:]:
            line((" " * _LABEL + part, "foreground"))

    if not added:
        # A23 item 20 (AC132): how to get a key and where it goes; its models
        # are not counted, as nothing lists them before a key is in.
        sent = say("card_host", host=host) if host else ""
        for words, role in (
            (hint, "foreground"),
            (sent if hosted else say("card_local"), "foreground"),
            (say("card_unknown") if hosted else "", "muted"),
        ):
            if words:
                wrapped(words, 0, role)
        text.append("\n")
        wrapped(say("config_add_it"), 0, "foreground")
        text.rstrip()
        return text
    word, role = provider_state(models, say)
    line((_DOT_AND_SPACE, role), (word, role))
    names = titles(models)
    failing = [
        (name, model)
        for name, model in zip(names, models, strict=True)
        if model.status == "failed"
    ]
    for name, model in failing:
        reason = why(model.reason, hosted, say) or say("config_why_key")
        said = say("config_fault", model=name, reason=reason)
        wrapped(said, 2, "warning")
    if failing:
        text.append("  ")
        text.append_text(keys_line(say("config_test_again"), say=say, style=style))
        text.append("\n")
    line()
    fact("model_last_test", last_check or say("model_test_unrecorded"))
    if hosted:
        stored = "config_stored_here" if stored_here else "config_stored_team"
        fact("config_stored", say(stored))
        fact("config_sent_to", say("config_sent_hosted", provider=label))
        fact("config_key", shown_key or say("config_hidden"))
    else:
        urls = [u for u in servers if u] or [u for u in (address,) if u]
        fact("config_sent_to", where_words(urls, "config_to_server", say))
        for url in dict.fromkeys(urls):
            fact("config_address", url)
    line()
    line((say("config_models_title"), "muted"))
    column = max((len(name) for name in names), default=0) + 3
    for name, model in zip(names, models, strict=True):
        glyph, key, role = model_state(model)
        status = say(key)
        if 2 + column + len(status) <= width:
            line(
                (glyph + " ", role),
                (name.ljust(column), "foreground"),
                (status, "muted"),
            )
        else:  # a row that does not fit puts its status on a line of its own
            parts = textwrap.wrap(name, width=max(width - 2, 8)) or [name]
            line((glyph + " ", role), (parts[0], "foreground"))
            for part in parts[1:]:
                line(("  " + part, "foreground"))
            line(("  " + status, "muted"))
        if model.label:  # the full id under the provider's name (AC110)
            for part in id_lines(model.name, width - 2):
                line(("  " + part, "muted"))
        if model.router:  # what a router is, and who answered it last (AC111)
            said = say(
                "config_router_free" if model.name == FREE_ROUTER else "config_router"
            )
            if model.answered_by:
                said += _BETWEEN + say(
                    "config_router_answered", model=model.answered_by
                )
            wrapped(said, 2, "muted")
    text.rstrip()
    return text
