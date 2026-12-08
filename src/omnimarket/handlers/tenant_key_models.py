# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The models a tenant key is registered with: named, or asked for, never left out (OMN-25070 amendment 8).

Since OMN-20844 the gateway refuses a key whose provider has the customer choose the
model (OpenRouter) when no model comes with it, but only after the key was sent. This
decides first, on this machine: a model named is kept, a terminal is asked, and a script
is refused with the same line the local key commands use. Nothing is sent before then.
"""

from __future__ import annotations

from collections.abc import Callable

import click

from omnimarket.handlers import openai_compatible_endpoint as endpoints
from omnimarket.handlers.model_key_words import model_not_chosen_line

__all__ = ["key_models"]


def key_models(
    provider: str,
    plan: str | None,
    named: tuple[str, ...],
    ask_model: Callable[[str], str],
) -> tuple[str, ...]:
    """``named`` when it holds models; else the one the person is asked for, if the provider needs one.

    ``ask_model`` asks at a terminal and raises ``click.ClickException`` with the
    not-chosen line when stdin is not one. A provider whose catalogue row does not have the
    customer choose keeps no models, as before.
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
