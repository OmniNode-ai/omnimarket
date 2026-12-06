# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""``onex local`` -- the local deployment's own install-time surface (OMN-18699).

Two subcommands:

``onex local init``
    Mint this install's tenant identity, once, and declare its runtime lane
    (OMN-19750): select the local-home overlay source and write the shipped
    ``runtime.lane`` example document there. Idempotent: a second run reports
    what it already has and changes nothing.

``onex local identity``
    Print it. Read-only, and refuses rather than inventing one when the install
    has never been initialised.

**Why a new group rather than an existing entrypoint.** The natural candidates
all fail on one of two grounds. ``onex init``, ``onex config init``,
``onex bootstrap apply`` and ``onex install`` live in ``omnibase_core``, which
cannot import ``omnimarket`` -- the dependency runs the other way, so the
distribution that owns the local delegation store is not reachable from any of
them. ``onex market`` is in the right distribution but is scoped, in its own
group docstring, to discovering and installing ONEX market packages; an identity
mint there would be a second meaning for one word. ``onex delegate`` is a
command, not a group, and lives in ``omnibase_infra``. So this is a new group in
the distribution that owns the store, and it is deliberately the only one.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import os
import socket
import sqlite3
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

import click
import yaml

from omnimarket.enums.enum_dashboard_start_fault import (
    DASHBOARD_FAULT_PREFIX,
    UPDATING_LOCAL_DATA,
    EnumDashboardStartFault,
)
from omnimarket.local_deployment.tenant_identity import (
    LocalTenantIdentityError,
    mint_local_tenant_identity,
    read_local_tenant_identity,
)
from omnimarket.models.model_local_runtime_lane import (
    LocalRuntimeLaneError,
    declare_local_runtime_lane,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.bundle import (
    DashboardBundleError,
    ensure_bundle,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
    DashboardPortError,
    DashboardUpgradeError,
    HandlerLocalDashboardServe,
    open_dashboard_log,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.models import (
    DashboardBindError,
    ModelLocalDashboardServeRequest,
    resolve_dashboard_bind,
)
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard import (
    attach_dashboard_lifecycle,
)
from omnimarket.nodes.node_onex_setup_effect.cli_local_view import (
    render_local_identity as _render,
)
from omnimarket.projection.sqlite_database import default_evidence_db_path

__all__ = ["dashboard_command", "identity_command", "init_command", "local_group"]


@click.group("local")
def local_group() -> None:  # stub-ok: click group, subcommands added below
    """Manage this local onex deployment."""


@local_group.command("init")
@click.option(
    "--tenant-id",
    "tenant_id",
    type=str,
    default=None,
    help=(
        "Adopt an identity this install's existing records already carry, "
        "instead of minting a fresh one. Refused if it disagrees with an "
        "identity already recorded here."
    ),
)
@click.option(
    "--tenant-slug",
    "tenant_slug",
    type=str,
    default=None,
    help="The registry-mirror key for this identity. Derived from it if omitted.",
)
@click.option(
    "--store",
    "store",
    type=click.Path(path_type=Path),
    default=None,
    help="Local delegation store. Defaults to this install's own.",
)
@click.option("--json", "as_json", is_flag=True, help="Emit machine JSON.")
def init_command(
    tenant_id: str | None,
    tenant_slug: str | None,
    store: Path | None,
    as_json: bool,
) -> None:
    """Mint this install's tenant identity and declare its runtime lane. Safe to re-run."""
    resolved_store = store or default_evidence_db_path()
    parsed: UUID | None = None
    if tenant_id is not None:
        try:
            parsed = UUID(tenant_id)
        except ValueError as exc:
            # Refused rather than slugified: an identity that is not a UUID
            # cannot be confirmed against the registry mirror, so accepting one
            # here would only move the failure to the first evidence write.
            raise click.ClickException(
                f"--tenant-id must be a UUID; got {tenant_id!r}"
            ) from exc
    try:
        identity = mint_local_tenant_identity(
            db_path=resolved_store, tenant_uuid=parsed, tenant_slug=tenant_slug
        )
    except LocalTenantIdentityError as exc:
        raise click.ClickException(str(exc)) from exc
    try:
        lane = declare_local_runtime_lane()
    except LocalRuntimeLaneError as exc:
        raise click.ClickException(str(exc)) from exc
    _render(identity, store=resolved_store, as_json=as_json, lane=lane)


@local_group.command("identity")
@click.option(
    "--store",
    "store",
    type=click.Path(path_type=Path),
    default=None,
    help="Local delegation store. Defaults to this install's own.",
)
@click.option("--json", "as_json", is_flag=True, help="Emit machine JSON.")
def identity_command(store: Path | None, as_json: bool) -> None:
    """Print this install's tenant identity, or refuse if it has none."""
    resolved_store = store or default_evidence_db_path()
    try:
        identity = read_local_tenant_identity(db_path=resolved_store)
    except LocalTenantIdentityError as exc:
        raise click.ClickException(str(exc)) from exc
    if identity is None:
        raise click.ClickException(
            "this install has never minted a tenant identity. Run "
            "`onex local init` once. No identity will be invented for it."
        )
    _render(identity, store=resolved_store, as_json=as_json)


def _free_port(host: str) -> int:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as probe:
        probe.bind((host, 0))
        return int(probe.getsockname()[1])


def _start_fault(
    fault: EnumDashboardStartFault,
    error: BaseException,
    owned: bool,
    cause: str | None = None,
) -> click.ClickException:
    """The cause goes to the log; the person reads one plain sentence (AC37).

    ``cause`` is a short plain phrase, such as "port 8790 is in use", said in
    the log and in the sentence (A23 item 32)."""
    with os.fdopen(open_dashboard_log(), "a") as log:
        if cause:
            log.write(f"onex dashboard: could not start: {cause}\n")
        traceback.print_exception(error, file=log)
    if owned:
        click.echo(
            DASHBOARD_FAULT_PREFIX + fault.value + (f": {cause}" if cause else "")
        )
    return click.ClickException(fault.said(cause))


def _record_foreground(request: ModelLocalDashboardServeRequest) -> None:
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import (
        HandlerSetupDashboard,
    )

    try:
        # On a thread of its own: the credential store runs its own event loop.
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(
                HandlerSetupDashboard().record_foreground,
                request.port,
                request.access_token,
            ).result()
    except Exception as exc:  # serving matters more than being found
        logging.getLogger(__name__).warning(
            "onex dashboard: status will not see this dashboard: %s", exc
        )


# A23 item 24 (AC136): `onex dashboard --help` is short customer help; the
# notes for the people who build onex, and --overlay, show under --help-all.
_DASHBOARD_NOTES = """
    With no subcommand, serves this install's projection exposures to the local
    dashboard in the foreground (OMN-19976). `onex dashboard` is a top-level
    command (plan T2.3) registered from cli_local, the local deployment surface
    (canonical file shape, OMN-20304); node_local_dashboard_serve_effect owns the
    serving. --overlay names a document carrying dashboard.bind (host:port,
    loopback only).
"""


def _dashboard_help_all(
    ctx: click.Context, _param: click.Parameter, value: bool
) -> None:
    """``--help-all``: every option and the developer notes, on a copy of the group."""
    if not value or ctx.resilient_parsing:
        return
    everything = copy.copy(ctx.command)
    shown = []
    for param in ctx.command.params:
        param = copy.copy(param)
        if isinstance(param, click.Option):
            param.hidden = False
        shown.append(param)
    everything.params = shown
    everything.help = (
        f"{inspect.cleandoc(ctx.command.help or '')}\n\nDeveloper notes\n\n"
        f"{inspect.cleandoc(_DASHBOARD_NOTES)}"
    )
    click.echo(everything.get_help(ctx), color=ctx.color)
    raise click.exceptions.Exit(0)


@click.group("dashboard", invoke_without_command=True)
@click.option(
    "--overlay",
    "overlay_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    hidden=True,
    help="Overlay document carrying dashboard.bind (host:port, loopback only).",
)
@click.option(
    "--help-all",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=_dashboard_help_all,
    help="Show every option and the notes for developers.",
)
@click.pass_context
def dashboard_command(ctx: click.Context, overlay_path: Path | None) -> None:
    """Start, stop or open your onex dashboard.

    \b
    Examples:
      onex dashboard start         start it on this computer
      onex dashboard open --local  open it in your browser
      onex dashboard stop          stop it
    """
    if ctx.invoked_subcommand is not None:
        if overlay_path is not None:
            raise click.ClickException(
                "--overlay configures foreground serving; omit it for lifecycle commands."
            )
        return
    loaded = (
        yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
        if overlay_path is not None
        else None
    )
    overlay = loaded if isinstance(loaded, dict) else {}
    try:
        host, port = resolve_dashboard_bind(overlay)
    except DashboardBindError as exc:
        raise click.ClickException(str(exc)) from exc
    # Set by the lifecycle that started this process; it reads the faults.
    owned = "ONEX_DASHBOARD_TOKEN_FILE" in os.environ
    try:
        if port == 0:
            port = _free_port(host)
    except OSError as exc:
        raise _start_fault(EnumDashboardStartFault.PORT, exc, owned) from exc
    # OMN-20705: the pages are fetched and verified before the address is
    # announced. A bundle that cannot be fetched or fails its checksum ends the
    # command here, non-zero and said on stderr, rather than after it has
    # printed an address that serves nothing.
    try:
        pages = ensure_bundle()
    except DashboardBundleError as exc:
        raise _start_fault(
            EnumDashboardStartFault.PAGES,
            exc,
            owned,
            "the dashboard files are missing or damaged",
        ) from exc
    try:
        identity = read_local_tenant_identity()
    except (LocalTenantIdentityError, sqlite3.Error, OSError) as exc:
        raise _start_fault(EnumDashboardStartFault.STORE, exc, owned) from exc
    tenant = None if identity is None else str(identity.tenant_uuid)
    # OMN-26226: the canonical setup lifecycle may mint a start token into
    # an owner-only file; a direct run mints its own. The token is never
    # announced here; `onex dashboard open` builds the authenticated URL.
    request = ModelLocalDashboardServeRequest(host=host, port=port, tenant_id=tenant)

    def announce() -> None:
        # OMN-26620 AC45: a dashboard run by hand is recorded like a started
        # one, before its address is said, so status and stop find it.
        if not owned and tenant is not None:
            _record_foreground(request)
        # The address stays first on this line: the setup lifecycle reads its
        # port from it (handler_setup_dashboard). The rest of the line says it
        # needs this start's token, so the address is never offered as the
        # thing to open.
        click.echo(
            f"onex dashboard: http://{host}:{port}/ is serving and needs this start's token; to open the dashboard, press Enter in the TUI, use the Open button, or run `onex dashboard open`."
        )

    handler = HandlerLocalDashboardServe(
        pages=pages,
        on_updating=lambda: click.echo(UPDATING_LOCAL_DATA),
        on_serving=announce,
    )
    try:
        asyncio.run(handler.handle(request))
    except DashboardUpgradeError as exc:
        raise _start_fault(EnumDashboardStartFault.UPGRADE, exc, owned) from exc
    except DashboardPortError as exc:
        raise _start_fault(
            EnumDashboardStartFault.PORT, exc, owned, f"port {port} is in use"
        ) from exc
    except sqlite3.Error as exc:
        raise _start_fault(EnumDashboardStartFault.STORE, exc, owned) from exc


attach_dashboard_lifecycle(dashboard_command)
