# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI composition over the canonical setup dashboard lifecycle owner."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import traceback
import urllib.parse
from pathlib import Path

import click
import httpx
import yaml
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)

from omnimarket.enums.enum_dashboard_start_fault import (
    DASHBOARD_ACTION_FAULTS,
    UPDATING_LOCAL_DATA,
    EnumDashboardStartFault,
)
from omnimarket.nodes.node_onex_sign_in_effect.cli import (
    browser_can_open,
    sign_in_required,
    signed_in_dashboard,
)


def _dashboard_lifecycle(
    action: str, json_output: bool, correlation_id: str | None = None
) -> None:
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import (
        DashboardStartError,
        HandlerSetupDashboard,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
        ModelSetupObservation,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
        ModelSetupPlan,
    )

    owner = HandlerSetupDashboard()
    # To stderr, so a --json reply stays one document.
    owner.on_updating = lambda: click.echo(UPDATING_LOCAL_DATA, err=True)
    plan = ModelSetupPlan(
        workspace=Path.home(), components=("dashboard",), action="verify"
    )
    already = stopped = False
    try:
        if action == "start":
            already = owner.observe(plan).status == "success"
            # OMN-25070: the owner mints this install's identity when it has none.
            owner.apply(plan)
        elif action == "stop":
            stopped = owner.stop()
            observation = ModelSetupObservation(
                step="dashboard", status="success", evidence={"running": "false"}
            )
        if action != "stop":
            observation = owner.observe(plan)
    except DashboardStartError as error:
        _log_cause(error)
        raise click.ClickException(error.sentence) from error
    except sqlite3.Error as error:
        # OMN-25070: the local store was busy past the read timeout or is damaged.
        _log_cause(error)
        raise click.ClickException(EnumDashboardStartFault.STORE.sentence) from error
    except (OSError, RuntimeError, ValueError) as error:
        _log_cause(error)
        sentence = (
            EnumDashboardStartFault.STOPPED.sentence
            if action == "start"
            else DASHBOARD_ACTION_FAULTS[action]
        )
        raise click.ClickException(sentence) from error
    if json_output:
        click.echo(observation.model_dump_json())
    elif action == "stop":
        click.echo("Dashboard stopped." if stopped else "The dashboard is not running.")
    elif observation.status == "success":
        if already:
            click.echo("The dashboard is already running.")
        else:
            click.echo("Dashboard running.")
        click.echo("Run `onex dashboard open --local` to open it.")
    else:
        click.echo("The dashboard is not running.")
        if observation.fix:
            click.echo(observation.fix, err=True)
    if observation.status != "success":
        raise click.exceptions.Exit(1)


def _log_cause(error: BaseException) -> None:
    """The raw cause, kept for whoever has to look (AC9, AC37)."""
    from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
        open_dashboard_log,
    )

    with contextlib.suppress(OSError), os.fdopen(open_dashboard_log(), "a") as log:
        traceback.print_exception(error, file=log)


@click.command("start")
@click.option("--json", "json_output", is_flag=True)
def dashboard_start(json_output: bool) -> None:
    """Start your dashboard on this computer, or reuse the one running."""
    _dashboard_lifecycle("start", json_output)


@click.command("status")
@click.option("--json", "json_output", is_flag=True)
def dashboard_status(json_output: bool) -> None:
    """Say whether your dashboard is running and ready."""
    _dashboard_lifecycle("status", json_output)


@click.command("stop")
@click.option("--json", "json_output", is_flag=True)
def dashboard_stop(json_output: bool) -> None:
    """Stop the dashboard onex started."""
    _dashboard_lifecycle("stop", json_output)


_NOT_SIGNED_IN = "You are not signed in. Run `onex login` first."
_NO_ADDRESS = (
    "No hosted dashboard address is configured. Set dashboard.url in "
    "~/.onex/config.yaml."
)


def onex_root() -> Path:
    """The folder of what onex keeps for this person."""
    return Path.home() / ".onex"


def hosted_dashboard_url(onex_root: Path) -> str | None:
    """The hosted dashboard address for the selected environment, from configuration."""
    configured = ""
    config = onex_root / "config.yaml"
    if config.is_file():
        try:
            document = yaml.safe_load(config.read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError) as error:
            raise click.ClickException(f"onex cannot read {config}.") from error
        block = document.get("dashboard") if isinstance(document, dict) else None
        value = block.get("url") if isinstance(block, dict) else None
        configured = value.strip() if isinstance(value, str) else ""
    return configured.rstrip("/") or None


def _open_local(json_output: bool, correlation_id: str | None = None) -> None:
    """Open the local dashboard; its one-time token goes to the browser only."""
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import (
        DashboardStartError,
        HandlerSetupDashboard,
    )

    if sign_in_required() and signed_in_dashboard() is None:
        raise click.ClickException(_NOT_SIGNED_IN)
    try:
        found = HandlerSetupDashboard().open_address(correlation_id)
    except DashboardStartError as error:
        _log_cause(error)
        raise click.ClickException(error.sentence) from error
    except (OSError, RuntimeError, ValueError, httpx.HTTPError) as error:
        raise click.ClickException(
            "The local dashboard could not be read. Stop it and start it again."
        ) from error
    if found is None:
        raise click.ClickException(
            "The local dashboard is not running. Start it first."
        )
    url, address = found
    can_open = browser_can_open(
        no_browser=False, environ=os.environ, platform=sys.platform
    )
    if not can_open or click.launch(address.get_secret_value()) != 0:
        raise click.ClickException(
            "No browser could be opened here. The local dashboard opens only on the "
            "machine it runs on."
        )
    if json_output:
        click.echo(json.dumps({"opened": url}))
    else:
        click.echo(f"Dashboard: opened {url}")


@click.command("open")
@click.option("--local", is_flag=True, help="Open the local dashboard instead.")
@click.option("--json", "json_output", is_flag=True)
@click.option(
    "--correlation-id",
    "correlation_id",
    default=None,
    help="Open this run's Workflow page instead of the front page.",
)
def dashboard_open(json_output: bool, correlation_id: str | None, local: bool) -> None:
    """Open your dashboard in the browser (--local: the one on this computer)."""
    if correlation_id is not None:
        correlation_id = correlation_id.strip()
        if not correlation_id:
            raise click.UsageError("--correlation-id must not be blank")
    if local:
        _open_local(json_output, correlation_id)
        return
    root = onex_root()
    person = signed_in_dashboard()
    if person is None:
        try:
            StoreGatewayCredential(onex_home=root).load()
        except ModelOnexError as error:
            raise click.ClickException(_NOT_SIGNED_IN) from error
    configured = hosted_dashboard_url(root)
    if configured is not None:
        base, url = configured, configured + "/"
    elif person is not None:
        base, url = person
    else:
        raise click.ClickException(_NO_ADDRESS)
    if correlation_id is not None:
        url = (
            base
            + "/workflow?"
            + urllib.parse.urlencode({"correlation_id": correlation_id})
        )
    can_open = browser_can_open(
        no_browser=False, environ=os.environ, platform=sys.platform
    )
    if not can_open or click.launch(url) != 0:
        raise click.ClickException(
            f"No browser could be opened here. Open {url} yourself."
        )
    if json_output:
        click.echo(json.dumps({"opened": url}))
    else:
        click.echo(f"Dashboard: opened {url}")


def attach_dashboard_lifecycle(group: click.Group) -> None:
    for command in (dashboard_start, dashboard_status, dashboard_stop, dashboard_open):
        group.add_command(command)
