# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex update`` (OMN-25070).

Amended 2026-12-08 (amendment 6, AC32): the installer's look. The installed
version, one bar, one closing line and the docs address; the package changes
and uv's own lines go to ~/.onex/install.log. What it does is unchanged.
"""

from __future__ import annotations

import os
import sys

import click
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.handlers.cli_failure import fail, log_detail, say
from omnimarket.models.onex_update import EnumOnexUpdateStatus, ModelOnexUpdateRequest
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    DOCS_URL,
    LOG_NAME,
    HandlerOnexUpdate,
    OnexUpdateRefusedError,
)
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    EnumOnexDashboardAfterUpdate,
)

_BAR_WIDTH = 30


def _term_is_dumb() -> bool:
    return os.environ.get("TERM", "").lower() == "dumb"


def _a_person_is_there() -> bool:
    """A terminal that can show a question: TERM=dumb cannot, so it counts as no
    terminal, the same as a stdin that is not one (OMN-25070 0.0.4, B2)."""
    if _term_is_dumb():
        return False
    return sys.stdin.isatty() and sys.stdout.isatty()


class ProgressBar:
    """The installer's bar: redrawn in place in a terminal, printed once at 100%
    anywhere else, and never moving backwards."""

    def __init__(self) -> None:
        self._live = (
            sys.stdout.isatty() and not os.environ.get("CI") and not _term_is_dumb()
        )
        self._colour = self._live and not os.environ.get("NO_COLOR")
        encoding = (getattr(sys.stdout, "encoding", None) or "").lower()
        self._full, self._empty = (
            ("■", "■" if self._colour else "･") if "utf" in encoding else ("#", "-")
        )
        self._shown = -1

    def __call__(self, percent: int) -> None:
        if percent <= self._shown:
            return
        self._shown = percent
        if not self._live:
            return
        filled = percent * _BAR_WIDTH // 100
        done = self._full * filled
        rest = self._empty * (_BAR_WIDTH - filled)
        if self._colour:
            done = click.style(done, fg=(96, 165, 250))
            rest = click.style(rest, fg="bright_black")
            label = click.style(f"{percent:3d}%", fg=(96, 165, 250))
        else:
            label = f"{percent:3d}%"
        click.echo(f"\r{done}{rest} {label}", nl=False)

    def end(self, *, finished: bool) -> None:
        if self._live:
            if self._shown >= 0:
                click.echo("")
        elif finished:
            click.echo(f"{self._full * _BAR_WIDTH} 100%")


@click.command("update")
@click.option("--check", is_flag=True, help="Show the latest version and stop.")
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
            click.echo(f"Version {plan.installed} already installed")
            if not check:
                _repair_delegation(handler)
            return
        click.echo(f"Installed version: onex {plan.installed}.")
        if plan.status is EnumOnexUpdateStatus.AHEAD:
            click.echo(
                f"onex {plan.installed} is newer than {plan.target}; nothing was changed."
            )
            return
        if check:
            click.echo(f"Latest version:    onex {plan.target}.")
            click.echo("")
            click.echo("Run onex update to update.")
            return
        click.echo("")
        if (
            not yes
            and _a_person_is_there()
            and not click.confirm(
                f"Update to onex {plan.target}?", default=True, prompt_suffix=" "
            )
        ):
            click.echo("Nothing was changed.")
            return
    except OnexUpdateRefusedError as error:
        log_detail("onex update", error.detail)
        raise click.ClickException(error.message) from error
    except ModelOnexError as error:
        fail("cli_failed_try_doctor", command="onex update", detail=error.message)
    click.echo(f"Updating onex to version: {plan.target}")
    bar = ProgressBar()
    try:
        result = handler.apply(request, plan, progress=bar)
    except OnexUpdateRefusedError as error:
        bar.end(finished=False)
        log_detail("onex update", error.detail)
        if not handler.uv_ran:
            raise click.ClickException(error.message) from error
        # uv's own lines are in install.log, so the failure points there (AC30, AC32).
        details = say("update_details_log", log=LOG_NAME)
        raise click.ClickException(f"{error.message}\n{details}") from error
    except ModelOnexError as error:
        bar.end(finished=False)
        fail("cli_failed_try_doctor", command="onex update", detail=error.message)
    bar.end(finished=True)
    click.echo("")
    click.echo(f"Updated to onex {plan.target}. Your settings and login stay.")
    if result.dashboard is EnumOnexDashboardAfterUpdate.RESTARTED:
        click.echo("Your dashboard was restarted on the new version.")
    elif result.dashboard is EnumOnexDashboardAfterUpdate.RESTART_FAILED:
        click.echo(
            "Your dashboard could not be restarted. Run `onex dashboard start`.",
            err=True,
        )
    click.echo(f"For what changed visit {DOCS_URL}")
    _repair_delegation(handler)


def _repair_delegation(handler: HandlerOnexUpdate) -> None:
    """Repair an older delegation setup, saying what ``delegation on`` said."""
    answer = handler.repair_delegation()
    if answer is None:
        return
    said = answer.get("restart_note" if answer.get("status") == "on" else "fix")
    if isinstance(said, str) and said:
        click.echo(said, err=answer.get("status") != "on")
