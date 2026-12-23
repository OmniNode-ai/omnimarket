# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The body of ``onex work-ledger serve`` (OMN-19609): check the options, build the handler, run the serve on the bus.

It lives in the node's package so the command module holds only the options. A serve with a ledger file and a local
append command, or one with the database alone, goes through the same steps.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shlex
import signal
import sys
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path

import click

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.bus_binding.select import default_state_dir
from omnimarket.handlers.work_ledger_consume.consume_watch import (
    ConsumeWatch,
    load_consume_watch_policy,
    readiness_probe,
)
from omnimarket.handlers.work_ledger_consume.writer_overlay_watch import (
    follow_overlay_writers,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ledger_host import (
    ledger_host_capture,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    LEDGER_NAME,
    ServeModeFollower,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.row_event_publish import (
    BusAcceptedSink,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    database_serve_handler,
    local_serve_handler,
    take_serve_lock,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerAppendCommand,
)
from omnimarket.work_ledger_bus.bus import (
    WORK_LEDGER_APPEND_NODE,
    WorkLedgerAppendHost,
    load_work_ledger_append_topics,
    node_contract,
)


def serve_ledger(
    *,
    open_bus: Callable[[], AbstractAsyncContextManager[ProtocolLabRunBus]],
    bus_lane: str | None,
    host_name: str,
    ledger: Path | None,
    append_command: str | None,
    database_only: bool,
    writer_principal: tuple[str, ...],
    operator_principal: str | None,
    operator_capture: bool,
) -> None:
    """Serve append commands until stopped; a refused option is a usage error, a bus that will not open exits 69."""
    if database_only:
        if ledger is not None or append_command is not None:
            raise click.UsageError(
                "--database-only serves no file: it takes neither --ledger nor --append-command"
            )
        if operator_capture and operator_principal is None:
            raise click.UsageError(
                "--operator-capture needs --operator-principal on a serve with no ledger file"
            )
    elif ledger is None or append_command is None:
        raise click.UsageError(
            "serve takes --ledger and --append-command, or --database-only"
        )
    try:
        argv = shlex.split(append_command or "")
    except ValueError as exc:
        raise click.UsageError(f"--append-command: {exc}") from exc
    if not argv and not database_only:
        raise click.UsageError("--append-command must not be empty")
    if not writer_principal:
        raise click.UsageError(
            "serve requires at least one --writer-principal (ONEX_WORK_LEDGER_WRITER_PRINCIPALS)"
        )
    topics = load_work_ledger_append_topics()
    try:
        for principal in (*writer_principal, *filter(None, [operator_principal])):
            topics.writer_command_topic(principal)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    # One serve process per ledger file: a second one (or an old one still
    # finishing after a rebalance) would let two check-then-append steps overlap
    # (model review of the ledger bus append model).
    # A serve with no file holds the same lock for this host: two on one host would share one group member's name.
    state_dir = default_state_dir()
    take_serve_lock(ledger or state_dir / "work-ledger-serve" / "database")
    if ledger is None:
        append_runner = None
        handler = database_serve_handler(
            host_name, writer_principal, operator_principal
        )
    else:
        append_runner = LocalLedgerAppendCommand(argv)
        handler = local_serve_handler(
            append_runner, ledger, host_name, writer_principal, operator_principal
        )

    async def main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        async with open_bus() as opened:
            host = WorkLedgerAppendHost(
                opened,
                handler,
                writer_principals=writer_principal,
                operator_principal=operator_principal,
            )

            # OMN-21622: the overlay's machine rows are writers too, followed while serving,
            # so a newly declared machine never needs this unit rendered again.
            writers = await follow_overlay_writers(host, handler, writer_principal)
            # OMN-19609 (RULING 2026-12-05T21:56:28Z): the settings store's work_ledger_serve_mode says
            # whether accepted rows land on the file or the database alone; the serve follows it, from before its first command.
            # A serve with no file starts on the database and stays there.
            mode = ServeModeFollower(
                handler,
                ledger_name=ledger.name if ledger else LEDGER_NAME,
                ledger=ledger,
                database_only=database_only,
                # OMN-20539: row events go out on this bus and are acknowledged before the receipt.
                accepted_sink=BusAcceptedSink(
                    opened,
                    asyncio.get_running_loop(),
                    ack_timeout_s=float(
                        node_contract(WORK_LEDGER_APPEND_NODE)["row_event_publish"][
                            "ack_timeout_seconds"
                        ]
                    ),
                ),
            )
            mode.start()
            await host.start()
            # OMN-20275: retake the subscriptions when the broker drops the group; degraded and alarmed.
            watch = ConsumeWatch(
                host,
                readiness_probe(
                    opened, lambda: host.serving_topics, shared_groups=database_only
                ),
                load_consume_watch_policy(),
                host_name=host_name,
                state_dir=state_dir,
            )
            watch.start()
            # OMN-20905 (RULING 2026-10-10T22:40:43Z): the operator capture runs beside the
            # append host, off the same bus, through the same append runner.
            capture = (
                ledger_host_capture(
                    opened,
                    ledger=ledger,
                    append_runner=append_runner,
                    append_handler=handler,
                    bus_lane=bus_lane,
                )
                if operator_capture
                else None
            )
            if capture is not None:
                await capture.start()
            try:
                await stop.wait()
            finally:
                await mode.stop()
                await writers.stop()
                await watch.stop()
                if capture is not None:
                    await capture.stop()
                await host.stop()

    try:
        asyncio.run(main())
    except LabRunBusError as exc:
        click.echo(f"bus: {exc}", err=True)
        sys.exit(69)
