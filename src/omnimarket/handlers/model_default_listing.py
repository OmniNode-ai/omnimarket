# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex models default-model``'s body: the best match on a key's own model list."""

from __future__ import annotations

from collections.abc import Callable

import click

from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers import openai_compatible_endpoint as endpoints
from omnimarket.handlers.model_key_words import (
    key_check_refusal,
    model_not_chosen_line,
)
from omnimarket.handlers.model_provider_labels import MODEL_LABELS
from omnimarket.handlers.routing.byok_model_discovery import discover_byok_model_sync
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)


def listed_default_model(provider: str, read_key: Callable[[], str]) -> str:
    """The best match on the key's own model list, or a plain refusal naming the way out.

    ``onex models default-model``'s body, moved from cli_secret (OMN-26620 Amendment 23
    fixer f17, item 2). ``read_key`` is called only when there is a list to read.
    """
    label = MODEL_LABELS.get(provider, provider)
    choose = f"Name one with onex models add {provider} --model <model id>"
    backend = resolve_byok_provider_backend(provider)
    if backend is None or backend.endpoint_from_registration:
        raise model_keys.ModelKeyRefusedError(
            f"{label} has no model list to read a default from. {choose}"
        )
    discovery = discover_byok_model_sync(backend, read_key())
    refusal = key_check_refusal(provider, discovery, adding=False)
    if refusal is not None:
        raise model_keys.ModelKeyRefusedError(refusal)
    if discovery.model is None:
        raise model_keys.ModelKeyRefusedError(
            f"could not read {label}'s model list just now, so no default can be "
            f"named. {choose}"
        )
    return discovery.model


def key_models(
    provider: str,
    plan: str | None,
    named: tuple[str, ...],
    ask_model: Callable[[str], str],
) -> tuple[str, ...]:
    """The models a tenant key is registered with: named, or asked for, never left out.

    OMN-25070 amendment 8. Since OMN-20844 the gateway refuses a key whose provider has
    the customer choose the model (OpenRouter) when no model comes with it, but only after
    the key was sent. This decides first, on this machine: a model named is kept, a
    terminal is asked (``ask_model`` raises the not-chosen line when stdin is not one),
    and a provider outside the catalogue keeps no models, as before.
    """
    if named:
        return named
    backend = endpoints.key_backend(provider, plan)
    if backend is None or not backend.customer_chooses_model:
        return ()
    chosen = ask_model(provider).strip()
    if not chosen:
        raise click.ClickException(model_not_chosen_line(provider))
    return (chosen,)
