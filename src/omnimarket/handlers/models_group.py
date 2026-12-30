# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``onex models`` group: its help, the list, and a hint for a bare provider name.

``onex models`` alone prints the list of ``onex models list``, then how to add one
(OMN-26620 AC193). ``onex models gemini`` is not a command; the working form is
``onex models add gemini``. A listed provider name given bare exits non-zero
with a one-line hint naming that form; any other unknown name keeps Click's own
refusal unchanged.

``onex models --help`` shows the commands of every day in whole sentences, and the others
with ``--all`` (AC224), as the first help page of onex does.
"""

from __future__ import annotations

from collections.abc import Iterable
from itertools import takewhile
from pathlib import Path
from typing import Any, Final, cast

import click

from omnimarket.handlers import model_provider_labels as provider_labels
from omnimarket.handlers.cli_failure import fail, shown_path
from omnimarket.handlers.local_settings_file import LocalSettingsUnreadableError

MODELS_HELP = (
    "The models onex can use: a model server you run, or a provider with your own key. "
    "Set up any of them; onex chooses among them for each task."
)

#: What a person does with models, in the order they meet it; ``--all`` adds the rest.
EVERYDAY: Final[dict[str, str]] = {
    "list": "Show your providers, their models and the last test of each.",
    "add": "Add a provider with your key, or a model server you run.",
    "test": "Send one small task to check that a provider works.",
    "first": "Choose the model that every task tries first.",
    "only": "Keep your tasks on your own models, or on free ones.",
    "reorder": "Put a provider's models in the order they are tried.",
    "remove": "Remove a provider's key, or some of its models.",
}
_EXAMPLES: Final = (
    ("onex models add local", "a model server on this computer or your network"),
    ("onex models add openrouter", "a provider with your own key"),
    ("onex models only local", "no provider gets a task"),
)
#: In the context's ``meta``: every command is asked for.
_EVERYTHING: Final = f"{__name__}.everything"
_NEVER_CUT: Final = 10_000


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
        everything = click.Option(
            ["--all"],
            is_flag=True,
            expose_value=False,
            help="With --help: show all commands.",
        )
        super().__init__(
            name,
            invoke_without_command=True,
            callback=_list_when_alone,
            params=[everything],
            **kwargs,
        )

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        """Tab's list says the same about a command as the help page."""
        found = super().get_command(ctx, cmd_name)
        if found is not None and cmd_name in EVERYDAY:
            found.short_help = EVERYDAY[cmd_name]
        return found

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        own = set(takewhile(lambda word: word.startswith("-"), args))
        if "--all" in own and not ctx.resilient_parsing:
            if "--help" not in own:
                raise click.UsageError(
                    "--all goes with --help: onex models --help --all", ctx=ctx
                )
            ctx.meta[_EVERYTHING] = True
        return super().parse_args(ctx, args)

    def format_help(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        from omnibase_core.models.cli.model_cli_command_surface import (
            operator_switch_on,
        )

        self.format_usage(ctx, formatter)
        self.format_help_text(ctx, formatter)
        with formatter.section("Examples"):
            formatter.write_dl(_EXAMPLES)
        with formatter.section("Providers"):
            formatter.write_text(", ".join(provider_labels.offered_labels()))
        with formatter.section("Everyday commands"):
            formatter.write_dl(
                [
                    (name, said)
                    for name, said in EVERYDAY.items()
                    if name in self.commands
                ]
            )
        everything = ctx.meta.get(_EVERYTHING) or operator_switch_on()
        if everything:
            more = [name for name in self.list_commands(ctx) if name not in EVERYDAY]
            with formatter.section("More commands"):
                formatter.write_dl(self._sentences(ctx, more))
        click.Command.format_options(self, ctx, formatter)
        formatter.write_paragraph()
        if not everything:
            formatter.write_text("More commands: onex models --help --all")
        formatter.write_text("About one command: onex models COMMAND --help")

    def _sentences(
        self, ctx: click.Context, names: Iterable[str]
    ) -> list[tuple[str, str]]:
        """Each command that is not hidden, with its first sentence in full."""
        commands = [(name, self.get_command(ctx, name)) for name in names]
        return [
            (name, command.get_short_help_str(_NEVER_CUT))
            for name, command in commands
            if command is not None and not command.hidden
        ]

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
        except PermissionError as error:  # a file onex may not open is named (AC9)
            if not error.filename:
                raise
            fail(
                "cli_failed_read_file",
                command="onex models",
                detail=repr(error),
                file=shown_path(Path(error.filename)),
            )


__all__ = ["EVERYDAY", "MODELS_HELP", "ModelsGroup"]
