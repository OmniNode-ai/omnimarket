# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What ``onex dashboard`` says and records when a foreground start trips (OMN-26620).

The click command in ``omnimarket.cli.cli_local`` calls these; they hold no
command wiring of their own (canonical file shape, OMN-20304).
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import os
import sqlite3
import traceback
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import click

from omnimarket.enums.enum_dashboard_start_fault import (
    DASHBOARD_FAULT_PREFIX,
    UPDATING_LOCAL_DATA,
    EnumDashboardStartFault,
)
from omnimarket.local_deployment.tenant_identity import (
    LocalTenantIdentityError,
    ModelLocalTenantIdentity,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.bundle import (
    DashboardBundleError,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
    DashboardPortError,
    DashboardUpgradeError,
    HandlerLocalDashboardServe,
    open_dashboard_log,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.models import (
    ModelLocalDashboardServeRequest,
)

# A23 item 24 (AC136): `onex dashboard --help` is short customer help; the
# notes for the people who build onex, and --overlay, show under --help-all.
DASHBOARD_NOTES = """
    With no subcommand, serves this install's projection exposures to the local
    dashboard in the foreground (OMN-19976). `onex dashboard` is a top-level
    command (plan T2.3) registered from cli_local, the local deployment surface
    (canonical file shape, OMN-20304); node_local_dashboard_serve_effect owns the
    serving. --overlay names a document carrying dashboard.bind (host:port,
    loopback only).
"""


def start_fault(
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


@contextmanager
def start_fault_scope(
    fault: EnumDashboardStartFault,
    caught: type[BaseException] | tuple[type[BaseException], ...],
    owned: bool,
    cause: str | None = None,
) -> Iterator[None]:
    """Turn ``caught`` raised inside the block into the start fault ``fault``."""
    try:
        yield
    except caught as exc:
        raise start_fault(fault, exc, owned, cause) from exc


def record_foreground(request: ModelLocalDashboardServeRequest) -> None:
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


def make_announcer(
    request: ModelLocalDashboardServeRequest,
    host: str,
    port: int,
    record: bool,
) -> Callable[[], None]:
    """The ``on_serving`` callback: record a hand-run dashboard, then say its address."""

    def announce() -> None:
        # OMN-26620 AC45: a dashboard run by hand is recorded like a started
        # one, before its address is said, so status and stop find it.
        if record:
            record_foreground(request)
        # The address stays first on this line: the setup lifecycle reads its
        # port from it (handler_setup_dashboard). The rest of the line says it
        # needs this start's token, so the address is never offered as the
        # thing to open.
        click.echo(
            f"onex dashboard: http://{host}:{port}/ is serving and needs this start's token; to open the dashboard, press Enter in the TUI, use the Open button, or run `onex dashboard open`."
        )

    return announce


def dashboard_help_all(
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
        f"{inspect.cleandoc(DASHBOARD_NOTES)}"
    )
    click.echo(everything.get_help(ctx), color=ctx.color)
    raise click.exceptions.Exit(0)


@contextmanager
def serve_fault_scope(owned: bool, port: int) -> Iterator[None]:
    """The faults serving can raise, matched in this order."""
    try:
        yield
    except DashboardUpgradeError as exc:
        raise start_fault(EnumDashboardStartFault.UPGRADE, exc, owned) from exc
    except DashboardPortError as exc:
        raise start_fault(
            EnumDashboardStartFault.PORT, exc, owned, f"port {port} is in use"
        ) from exc
    except sqlite3.Error as exc:
        raise start_fault(EnumDashboardStartFault.STORE, exc, owned) from exc


def serve_foreground(
    host: str,
    port: int,
    *,
    free_port: Callable[[str], int],
    ensure_pages: Callable[[], Path],
    read_identity: Callable[[], ModelLocalTenantIdentity | None],
    serve_handler: type[HandlerLocalDashboardServe],
) -> None:
    """Serve the dashboard in the foreground, saying each fault plainly.

    The four collaborators come from the CLI module so a caller can replace
    them there."""
    # Set by the lifecycle that started this process; it reads the faults.
    owned = "ONEX_DASHBOARD_TOKEN_FILE" in os.environ
    with start_fault_scope(EnumDashboardStartFault.PORT, OSError, owned):
        if port == 0:
            port = free_port(host)
    # OMN-20705: the pages are fetched and verified before the address is
    # announced. A bundle that cannot be fetched or fails its checksum ends the
    # command here, non-zero and said on stderr, rather than after it has
    # printed an address that serves nothing.
    with start_fault_scope(
        EnumDashboardStartFault.PAGES,
        DashboardBundleError,
        owned,
        "the dashboard files are missing or damaged",
    ):
        pages = ensure_pages()
    with start_fault_scope(
        EnumDashboardStartFault.STORE,
        (LocalTenantIdentityError, sqlite3.Error, OSError),
        owned,
    ):
        identity = read_identity()
    tenant = None if identity is None else str(identity.tenant_uuid)
    # OMN-26226: the canonical setup lifecycle may mint a start token into
    # an owner-only file; a direct run mints its own. The token is never
    # announced here; `onex dashboard open` builds the authenticated URL.
    request = ModelLocalDashboardServeRequest(host=host, port=port, tenant_id=tenant)
    handler = serve_handler(
        pages=pages,
        on_updating=lambda: click.echo(UPDATING_LOCAL_DATA),
        on_serving=make_announcer(
            request, host, port, record=not owned and tenant is not None
        ),
    )
    with serve_fault_scope(owned, port):
        asyncio.run(handler.handle(request))


help_all_option = click.option(
    "--help-all",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=dashboard_help_all,
    help="Show every option and the notes for developers.",
)
