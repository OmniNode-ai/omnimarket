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

import socket
import sqlite3
from pathlib import Path
from uuid import UUID

import click
import yaml

from omnimarket.handlers.cli_failure import fail
from omnimarket.handlers.cli_identity_failure import fail_identity
from omnimarket.handlers.dashboard_start_faults import (
    help_all_option,
    serve_foreground,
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
    ensure_bundle,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
    HandlerLocalDashboardServe,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.models import (
    DashboardBindError,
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
            fail(
                "local_tenant_id_not_uuid",
                command="onex local init",
                detail=f"--tenant-id {tenant_id!r}: {exc}",
            )
    try:
        identity = mint_local_tenant_identity(
            db_path=resolved_store, tenant_uuid=parsed, tenant_slug=tenant_slug
        )
    except LocalTenantIdentityError as exc:
        fail_identity(exc, command="onex local init")
    except (sqlite3.Error, OSError) as exc:
        fail("local_store_unreadable", command="onex local init", detail=repr(exc))
    try:
        lane = declare_local_runtime_lane()
    except LocalRuntimeLaneError as exc:
        fail(exc.word, command="onex local init", detail=exc.detail, **exc.values)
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
        fail_identity(exc, command="onex local identity")
    except (sqlite3.Error, OSError) as exc:
        fail("local_store_unreadable", command="onex local identity", detail=repr(exc))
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


@click.group("dashboard", invoke_without_command=True)
@click.option(
    "--overlay",
    "overlay_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    hidden=True,
    help="Overlay document carrying dashboard.bind (host:port, loopback only).",
)
@help_all_option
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
    loaded = None
    if overlay_path is not None:
        try:
            loaded = yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, OSError, UnicodeError) as exc:
            fail(
                "dashboard_overlay_unreadable",
                command="onex dashboard",
                detail=repr(exc),
            )
    overlay = loaded if isinstance(loaded, dict) else {}
    try:
        host, port = resolve_dashboard_bind(overlay)
    except DashboardBindError as exc:
        fail(exc.word, command="onex dashboard", detail=exc.detail, **exc.values)
    serve_foreground(
        host,
        port,
        free_port=_free_port,
        ensure_pages=ensure_bundle,
        read_identity=read_local_tenant_identity,
        serve_handler=HandlerLocalDashboardServe,
    )


attach_dashboard_lifecycle(dashboard_command)
