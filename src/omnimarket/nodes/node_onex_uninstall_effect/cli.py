# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex uninstall`` (OMN-25070 AC34, spec amendment 6).

The installer's look: what goes, one question, one bar, how to install again.
--dry-run lists and removes nothing; --all also signs out and removes ~/.onex.
"""

from __future__ import annotations

import sys

import click
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.models.install_address import INSTALL_LINE
from omnimarket.nodes.node_onex_uninstall_effect.handlers.handler_onex_uninstall import (
    HandlerOnexUninstall,
)
from omnimarket.nodes.node_onex_uninstall_effect.models.model_onex_uninstall import (
    ModelOnexUninstallRequest,
)
from omnimarket.nodes.node_onex_update_effect.cli import ProgressBar, _term_is_dumb

#: The width of the dry run's first column, as the mock-up lines them up.
_WHAT_WIDTH = 24


def _a_person_is_there() -> bool:
    """A terminal that can show the question: TERM=dumb cannot, the same rule
    onex update follows (OMN-25070 0.0.4, B2)."""
    if _term_is_dumb():
        return False
    return sys.stdin.isatty() and sys.stdout.isatty()


@click.command("uninstall")
@click.option(
    "--all",
    "remove_settings",
    is_flag=True,
    help="Also sign out and remove your settings and login in ~/.onex.",
)
@click.option("--dry-run", is_flag=True, help="List what would go and remove nothing.")
@click.option("--yes", "-y", is_flag=True, help="Do not ask before removing.")
def uninstall_command(remove_settings: bool, dry_run: bool, yes: bool) -> None:
    """Remove onex; --all also removes settings, --dry-run shows what would go."""
    handler = HandlerOnexUninstall()
    request = ModelOnexUninstallRequest(
        remove_settings=remove_settings, dry_run=dry_run
    )
    try:
        plan = handler.plan(request)
    except ModelOnexError as error:
        raise click.ClickException(error.message) from error
    if dry_run:
        click.echo("Would remove:")
        for item in plan.items:
            click.echo(f"  {item.what:<{_WHAT_WIDTH}}{item.where}")
        click.echo("")
        click.echo("Nothing was removed. Run without --dry-run to remove.")
        return
    if not yes and not _a_person_is_there():
        raise click.ClickException(
            "onex uninstall asks before it removes anything, and there is no"
            " terminal to ask in. Nothing was removed.\n"
            "To remove onex without the question, run: onex uninstall -y"
        )
    click.echo(f"This removes onex {plan.version} from this computer.")
    if remove_settings:
        click.echo("It also signs you out and removes your settings in ~/.onex.")
    else:
        click.echo("Your settings and login in ~/.onex are kept.")
    if not yes and not click.confirm("Continue?", default=False, prompt_suffix=" "):
        click.echo("Nothing was changed.")
        return
    click.echo("")
    click.echo("Uninstalling onex")
    bar = ProgressBar()
    try:
        result = handler.apply(request, plan, progress=bar)
    except ModelOnexError as error:
        bar.end(finished=False)
        raise click.ClickException(error.message) from error
    bar.end(finished=True)
    click.echo("")
    for warning in result.warnings:
        click.echo(warning, err=True)
    click.echo("onex is uninstalled. To install again:")
    click.echo(INSTALL_LINE)
