# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex update`` (OMN-25070)."""

from __future__ import annotations

import sys

import click
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.handlers.cli_failure import fail, log_detail
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    HandlerOnexUpdate,
    OnexUpdateRefusedError,
)
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    EnumOnexDashboardAfterUpdate,
    EnumOnexUpdateStatus,
    ModelOnexUpdatePlan,
    ModelOnexUpdateRequest,
)


def _a_person_is_there() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _show(plan: ModelOnexUpdatePlan) -> None:
    click.echo(f"onex {plan.installed} is installed; {plan.target} is available.")
    click.echo("What changes:")
    width = max(len(change.name) for change in plan.changes)
    for change in plan.changes:
        click.echo(
            f"  {change.name:<{width}}  {change.installed or 'new'} -> {change.target}"
        )
    click.echo("Your settings and login stay.")


@click.command("update")
@click.option("--check", is_flag=True, help="Show what would change and stop.")
@click.option("--to", "target", help="Update to this version instead of the latest.")
@click.option("--yes", "-y", is_flag=True, help="Do not ask before updating.")
@click.option("--index-url", hidden=True)
@click.option("--find-links", type=click.Path(exists=True), hidden=True)
def update_command(
    check: bool,
    target: str | None,
    yes: bool,
    index_url: str | None,
    find_links: str | None,
) -> None:
    """Update onex in place; your settings and login stay."""
    handler = HandlerOnexUpdate()
    request = ModelOnexUpdateRequest(
        index_url=index_url, find_links=find_links, target=target
    )
    try:
        plan = handler.plan(request)
        if plan.status is EnumOnexUpdateStatus.CURRENT:
            click.echo(f"onex {plan.installed} is up to date.")
            if not check:
                _repair_delegation(handler)
            return
        if plan.status is EnumOnexUpdateStatus.AHEAD:
            click.echo(
                f"onex {plan.installed} is newer than {plan.target}; nothing was changed."
            )
            return
        _show(plan)
        if check:
            return
        if (
            not yes
            and _a_person_is_there()
            and not click.confirm("Update now?", default=True)
        ):
            click.echo("Nothing was changed.")
            return
        result = handler.apply(request, plan)
    except OnexUpdateRefusedError as error:
        log_detail("onex update", error.detail)
        raise click.ClickException(error.message) from error
    except ModelOnexError as error:
        fail("cli_failed_try_doctor", command="onex update", detail=error.message)
    click.echo(f"onex is now {plan.target}.")
    if result.dashboard is EnumOnexDashboardAfterUpdate.RESTARTED:
        click.echo("Your dashboard was restarted on the new version.")
    elif result.dashboard is EnumOnexDashboardAfterUpdate.RESTART_FAILED:
        click.echo(
            "Your dashboard could not be restarted. Run `onex dashboard start`.",
            err=True,
        )
    _repair_delegation(handler)


def _repair_delegation(handler: HandlerOnexUpdate) -> None:
    """Repair an older delegation setup, saying what ``delegation on`` said."""
    answer = handler.repair_delegation()
    if answer is None:
        return
    said = answer.get("restart_note" if answer.get("status") == "on" else "fix")
    if isinstance(said, str) and said:
        click.echo(said, err=answer.get("status") != "on")
