# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What onex models add local and onex models list show for providers (OMN-27629 AC16)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import click

from omnimarket.handlers import cli_failure
from omnimarket.handlers import model_provider_labels as provider_labels
from omnimarket.handlers.handler_model_keys import LOCAL_HOW
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    LocalModelUrlRefusedError,
    local_base_url,
    local_server_models,
)
from omnimarket.nodes.node_model_setup_effect.handlers.local_server_search import (
    find_local_servers,
    server_kinds,
    typed_server,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelStatus,
)

_ADD_LOCAL = "onex models add local"


def added_as(word: str) -> str:
    """The provider that ``onex models add WORD`` adds: a model server's own name
    (``ollama``) is a Local Provider on this computer (OMN-26620 AC190)."""
    return "local" if typed_server(word) else word.lower()


def server_and_models(
    word: str, url: str | None, models: tuple[str, ...], *, interactive: bool
) -> tuple[str, tuple[str, ...]]:
    """A Local Provider's address and models: as typed, else chosen from what is there."""
    if url is None:
        url = choose_server(word, interactive=interactive)
    return url, models or (pick_server_model(url, interactive=interactive),)


def typed_server_name(word: str) -> str | None:
    """The name of the model server a person means by ``word``, as it is typed first."""
    server = typed_server(word)
    return server.typed[0] if server else None


def choose_server(word: str, *, interactive: bool) -> str:
    """The address of a model server on this computer (OMN-26620 AC190).

    ``word`` is what was typed after ``onex models add``. A server's own name
    (``ollama``) is the choice already made; after ``local`` a person is offered what
    answers here and none is taken without a yes, and a script is told what to run.
    """
    named = typed_server(word)
    found = find_local_servers(only=named.name if named else None)
    if named:
        if not found:
            cli_failure.fail(
                "models_server_stopped", command=_ADD_LOCAL, server=named.name
            )
        return found[0].base_url
    if not found:
        *most, last = (server.name for server in server_kinds())
        cli_failure.fail(
            "models_server_none",
            command=_ADD_LOCAL,
            names=f"{', '.join(most)} and {last}",
            how=LOCAL_HOW,
        )
    if not interactive:
        cli_failure.fail(
            "models_server_name_one",
            command=_ADD_LOCAL,
            servers="\n".join(
                f"  {s.name}: {_ADD_LOCAL} --url {s.base_url} --model <name>"
                for s in found
            ),
        )
    if len(found) == 1:
        [one] = found
        ask = cli_failure.say(
            "models_server_use", server=one.name, address=one.base_url
        )
        chosen = int(click.confirm(ask, default=True))
    else:
        click.echo(cli_failure.say("models_servers_here"))
        for number, server in enumerate(found, start=1):
            click.echo(f"  {number}. {server.name}  {server.base_url}")
        chosen = click.prompt(
            cli_failure.say("models_server_pick", count=len(found)),
            type=click.IntRange(0, len(found)),
        )
    if not chosen:
        click.echo(cli_failure.say("models_server_declined"))
        raise SystemExit(1)
    return found[chosen - 1].base_url


def pick_server_model(url: str, *, interactive: bool) -> str:
    """The model a Local Provider runs, read from its server (OMN-27629 AC16).

    At a terminal the person picks one by number; a script is shown the server's
    models and asked for ``--model``, so nothing waits on a prompt.
    """
    command = _ADD_LOCAL
    try:
        base = local_base_url(url)
    except LocalModelUrlRefusedError as exc:
        cli_failure.fail("models_local_url_invalid", command=command, detail=repr(exc))
    served, why_not = local_server_models(base)
    if why_not is not None:
        cli_failure.fail("models_local_unread", command=command, detail=why_not)
    models = list(served)
    if not models:
        cli_failure.fail("models_local_empty", command=command)
    if not interactive:
        cli_failure.fail(
            "models_local_name_one", command=command, models=", ".join(models)
        )
    for number, model in enumerate(models, start=1):
        click.echo(f"  {number}. {model}")
    chosen = click.prompt(
        cli_failure.say("models_local_pick", count=len(models)),
        type=click.IntRange(1, len(models)),
    )
    return models[chosen - 1]


def offered_rows(
    rows: Iterable[ModelModelStatus], offered: Sequence[str]
) -> tuple[ModelModelStatus, ...]:
    """The rows onex models list prints, in the onex TUI's /config order.

    OMN-27629 AC16: the ten the TUI's /config offers (passed in), each once, set up or not; a
    key saved under a provider no longer offered shows only while it holds
    something. OMN-23413: the one tried first still leads.
    """
    rows = tuple(rows)
    have = {row.provider for row in rows}
    rows = (
        *(row for row in rows if row.set_up or row.provider in offered),
        *(ModelModelStatus(provider=p, set_up=False) for p in offered if p not in have),
    )
    listed_order = (*offered, *provider_labels.LISTED_PROVIDERS)
    order = {p: i for i, p in reversed(list(enumerate(listed_order)))}
    return tuple(
        sorted(
            rows, key=lambda r: (not r.tried_first, order.get(r.provider, len(order)))
        )
    )
