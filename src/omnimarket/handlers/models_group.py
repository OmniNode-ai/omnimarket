# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``onex models`` group: its help, the list, and a hint for a bare provider name.

``onex models`` alone prints the list of ``onex models list``, then how to add one
(OMN-26620 AC193). ``onex models gemini`` is not a command; the working form is
``onex models add gemini``. A listed provider name given bare exits non-zero
with a one-line hint naming that form; any other unknown name keeps Click's own
refusal unchanged.
"""

from __future__ import annotations

from typing import Any, cast

import click

from omnimarket.handlers import model_provider_labels as provider_labels
from omnimarket.handlers.local_settings_file import LocalSettingsUnreadableError

MODELS_HELP = (
    "Set up the models delegation can use: Google Gemini, OpenRouter, OpenAI, "
    "Reflection AI, Anthropic, Z.AI, OpenCode, OpenCode Go, a Local Provider (a "
    "server you run, by its address, with no key) or OpenAI-Compatible (any "
    "hosted address that speaks the OpenAI API, with a key).\n\nSet up any "
    "combination; delegation chooses among them for each task.\n\n"
    "Add a provider after setup with: onex models add <provider>."
)


@click.pass_context
def _list_when_alone(ctx: click.Context) -> None:
    """Print the list when ``onex models`` is all that was typed."""
    listing = cast(click.Group, ctx.command).get_command(ctx, "list")
    if ctx.invoked_subcommand is None and listing is not None:
        ctx.invoke(listing)
        click.echo(
            "\nAdd one: onex models add <provider>\nMore commands: onex models --help"
        )


class ModelsGroup(click.Group):
    """``onex models`` group with bare-provider hints; alone, it prints the list."""

    def __init__(self, name: str, **kwargs: Any) -> None:
        super().__init__(
            name, invoke_without_command=True, callback=_list_when_alone, **kwargs
        )

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        if args and not ctx.resilient_parsing:
            from omnimarket.nodes.node_model_setup_effect.handlers.local_server_search import (
                typed_server,
            )

            name = args[0].lower()
            if name not in self.commands and (
                name in provider_labels.TYPED_PROVIDERS or typed_server(name)
            ):
                raise click.UsageError(
                    f"No such command '{args[0]}'. "
                    f"Did you mean 'onex models add {name}'?",
                    ctx=ctx,
                )
        return super().resolve_command(ctx, args)

    def invoke(self, ctx: click.Context) -> object:
        """A damaged settings file is said in one sentence, without a traceback
        (OMN-26620 AC118); the exit is non-zero."""
        try:
            return super().invoke(ctx)
        except LocalSettingsUnreadableError as error:
            click.echo(str(error), err=True)
            ctx.exit(1)


__all__ = ["MODELS_HELP", "ModelsGroup"]
