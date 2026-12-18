# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What onex models add local and onex models list show for providers (OMN-27629 AC16)."""

from __future__ import annotations

from collections.abc import Iterable

import click

from omnimarket.handlers import cli_failure
from omnimarket.handlers import model_provider_labels as provider_labels
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    LocalModelUrlRefusedError,
    local_base_url,
    local_server_models,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelStatus,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)


def pick_server_model(url: str, *, interactive: bool) -> str:
    """The model a Local Provider runs, read from its server (OMN-27629 AC16).

    At a terminal the person picks one by number; a script is shown the server's
    models and asked for ``--model``, so nothing waits on a prompt.
    """
    command = "onex models add local"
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


def offered_rows(rows: Iterable[ModelModelStatus]) -> tuple[ModelModelStatus, ...]:
    """The rows onex models list prints, in the onex TUI's /config order.

    OMN-27629 AC16: the ten the TUI's /config offers, each once, set up or not; a
    key saved under a provider no longer offered shows only while it holds
    something. OMN-23413: the one tried first still leads.
    """
    rows = tuple(rows)
    offered = [p.provider for p in setup_provider_traits().offered()]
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
