# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex lab-work``: serve lab work units on a pool host, list the pool's
capacity, and place and send one unit over the bus (OMN-20105).

    onex lab-work run --repo OmniNode-ai/omnimarket --sha <pushed sha> \
        --lane <lane> --kafka-bootstrap <broker> -- uv run pytest tests/unit -q

``serve`` exits 71 when its worker holds one unit past two of its limits. ``run`` exits
with the command's own exit code when it ran, 75 when every advertising pool host is over
the bar (or lacks a needed tool), 69 when no pool host advertised at all, and 70 when the
unit was refused or could not be run. It never runs the command on the calling host
unless that host is a serving pool member placed like any other.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import uuid
from functools import partial
from pathlib import Path
from typing import cast

import click

from omnimarket.delegated_test_loop.lane_bus import (
    BusKind,
    LabRunBusError,
    open_lab_run_bus,
)
from omnimarket.lab_work.bus import (
    DEFAULT_MAX_COMMAND_AGE_SECONDS,
    LabWorkCaller,
    LabWorkHost,
)
from omnimarket.models.model_lab_unit_wait import EnumLabUnitWaitStep
from omnimarket.models.model_lab_unit_wait_setting import ModelLabUnitPlaceRequest
from omnimarket.nodes.node_lab_placement_compute.handlers import newest_per_host
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_unit_wait import (
    HandlerNodeLabUnitWait,
)
from omnimarket.nodes.node_lab_placement_compute.runtime_lab_judge import judge_command
from omnimarket.nodes.node_lab_work_unit_effect import (
    DEFAULT_ALLOWED_EXECUTABLES,
    DEFAULT_ALLOWED_OWNERS,
    HandlerHostCapacityAdvertiseEffect,
    HandlerLabWorkUnitEffect,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_unit_wait_effect import (
    HandlerLabUnitWaitEffect,
    report_receipt,
    unsent_exit,
)
from omnimarket.nodes.node_lab_work_unit_effect.models import WorkKind

EXIT_NO_HOST = 75
#: No pool host advertised at all: nothing could be checked. Kept apart from 75 (every host over the
#: bar) because the instruction differs: a serve process is down, or the interim ssh path is needed.
EXIT_NO_ADVERTISEMENT = 69
EXIT_NOT_RUN = 70
#: ``serve`` found its worker holding one unit past two of that unit's limits (alive and
#: still advertising, no longer working), or its advertiser silent past the contract's
#: ``capacity.silent_exit_seconds`` (alive and working, no longer visible to the pool, OMN-21811).
EXIT_STUCK_WORKER = 71

_bus_options = [
    click.option(
        "--omnibase-path",
        envvar="OMNIBASE_PATH",
        type=click.Path(file_okay=False, path_type=Path),
        default=None,
        help="Workspace root holding the lane declaration. Bound to $OMNIBASE_PATH.",
    ),
    click.option(
        "--bus",
        type=click.Choice(["kafka", "inmemory"]),
        default="kafka",
        show_default=True,
    ),
    click.option("--bus-lane", envvar="ONEX_LAB_WORK_BUS_LANE", help="The bus lane."),
    click.option("--kafka-bootstrap", default=None, help="The broker, named directly."),
]

_avoid_host_option = click.option(
    "--avoid-host",
    "avoid_hosts",
    multiple=True,
    envvar="ONEX_LAB_AVOID_HOSTS",
    callback=lambda _c, _p, v: {n.strip() for x in v for n in x.split(",")} - {""},
    help="Leave this pool host alone (repeatable; env: comma separated).",
)


def _with_bus_options(func: click.decorators.FC) -> click.decorators.FC:
    for option in reversed(_bus_options):
        func = option(func)
    return func


def _hard_exit(code: int) -> None:
    """Leave now. A wedged worker thread would otherwise block the interpreter's own
    shutdown, and the supervisor restarts the process only once it has exited."""
    logging.shutdown()
    os._exit(code)


async def serve_until_stopped(
    host: LabWorkHost, stop: asyncio.Event, max_commands: int
) -> int:
    """Serve until told to stop; leave the process non-zero when the host's worker is stuck."""
    while not stop.is_set():
        if host.stuck.is_set():
            await host.stop()
            _hard_exit(EXIT_STUCK_WORKER)
            return EXIT_STUCK_WORKER
        if max_commands and host.processed >= max_commands:
            return 0
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=1.0)
    return 0


lab_work_group = click.Group(
    "lab-work",
    help="Place heavy work on the pool host with the most free capacity, over the bus.",
)


@lab_work_group.command("serve")
@_with_bus_options
@click.option(
    "--host-name", required=True, help="This host's pool name (a deployment fact)."
)
@click.option("--max-units", type=int, default=1, show_default=True)
@click.option(
    "--rank-penalty",
    type=float,
    default=0.0,
    show_default=True,
    help="Added to this host's load per core for ranking only (an evidence-lane host).",
)
@click.option(
    "--allowed-owner",
    "allowed_owners",
    multiple=True,
    default=sorted(DEFAULT_ALLOWED_OWNERS),
)
@click.option(
    "--allowed-executable",
    "allowed_executables",
    multiple=True,
    default=sorted(DEFAULT_ALLOWED_EXECUTABLES),
)
@click.option("--max-command-age", type=int, default=DEFAULT_MAX_COMMAND_AGE_SECONDS)
@click.option(
    "--max-commands", type=int, default=0, help="Stop after this many units (0: serve)."
)
@click.option(
    "--work-root", type=click.Path(file_okay=False, path_type=Path), default=None
)
def serve_command(
    omnibase_path: Path | None,
    bus: BusKind,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
    host_name: str,
    max_units: int,
    rank_penalty: float,
    allowed_owners: tuple[str, ...],
    allowed_executables: tuple[str, ...],
    max_command_age: int,
    max_commands: int,
    work_root: Path | None,
) -> None:
    """Serve lab work units addressed to this host, and advertise its capacity."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    from omnimarket.nodes.node_lab_work_unit_effect import protocols

    async def main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        async with open_lab_run_bus(
            bus=bus,
            lane=bus_lane,
            kafka_bootstrap=kafka_bootstrap,
            omni_home=omnibase_path,
        ) as opened:
            host = LabWorkHost(
                opened,
                HandlerLabWorkUnitEffect.serving(
                    opened,
                    host_name,
                    work_root,
                    allowed_owners=allowed_owners,
                    allowed_executables=allowed_executables,
                ),
                HandlerHostCapacityAdvertiseEffect(),
                max_units=max_units,
                rank_penalty=rank_penalty,
                max_command_age_seconds=max_command_age,
                lane_reader=protocols.load_lane_reader().read,
            )
            await host.start()
            try:
                await serve_until_stopped(host, stop, max_commands)
            finally:
                await host.stop()

    try:
        asyncio.run(main())
    except LabRunBusError as exc:
        raise click.ClickException(f"bus: {exc}") from exc


@lab_work_group.command("hosts")
@_with_bus_options
@click.option(
    "--window", type=float, default=0.0, help="Seconds to listen (default 2 cadences)."
)
@click.option("--json", "as_json", is_flag=True)
@_avoid_host_option
def hosts_command(
    omnibase_path: Path | None,
    bus: BusKind,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
    window: float,
    as_json: bool,
    avoid_hosts: set[str],
) -> None:
    """Print the newest capacity advertisement of every serving pool host."""

    async def main() -> None:
        async with open_lab_run_bus(
            bus=bus,
            lane=bus_lane,
            kafka_bootstrap=kafka_bootstrap,
            omni_home=omnibase_path,
        ) as opened:
            caller = LabWorkCaller(opened)
            await caller.start()
            try:
                ads = await caller.collect(
                    window or 2 * caller.topics.cadence_seconds + 2
                )
            finally:
                await caller.stop()
        heard = newest_per_host(ads)
        newest = [ad for ad in heard if ad.host_name not in avoid_hosts]
        for ad in heard:
            if ad.host_name in avoid_hosts:
                click.echo(f"{ad.host_name}: left alone by the caller", err=True)
        if as_json:
            click.echo(
                json.dumps([ad.model_dump(mode="json") for ad in newest], indent=2)
            )
        elif not heard:
            click.echo("no pool host advertised in the window", err=True)
        for ad in [] if as_json else newest:
            click.echo(ad.describe())
        if heard and not newest:
            sys.exit(EXIT_NO_HOST)

    try:
        asyncio.run(main())
    except LabRunBusError as exc:
        raise click.ClickException(f"bus: {exc}") from exc


@lab_work_group.command("run", context_settings={"ignore_unknown_options": True})
@_with_bus_options
@click.option("--repo", required=True, help="owner/name on GitHub.")
@click.option("--sha", required=True, help="A full, PUSHED commit sha.")
@click.option("--lane", required=True, help="The lane sending the unit (attribution).")
@click.option(
    "--kind",
    type=click.Choice(["test", "build", "lint", "code_draft", "other"]),
    default="other",
    show_default=True,
)
@click.option("--timeout", "timeout_seconds", type=int, default=1800, show_default=True)
@click.option("--need", "need_tools", multiple=True, help="A tool the host must have.")
@_avoid_host_option
@click.option(
    "--host", "only_host", default=None, help="Preferred pool host (bar still applies)."
)
@click.option("--read-only", is_flag=True, help="The unit writes nothing on the host.")
@click.option("--max-load-per-core", type=float)
@click.option("--min-free-gb", "gib", type=float)
@click.option("--need-test-env", is_flag=True)
@click.option(
    "--window", type=float, default=0.0, help="Seconds to listen for advertisements."
)
@click.option("--dry-run", is_flag=True, help="Print the placement and send nothing.")
@click.option("--wait-seconds", type=int, help="Wait up to this long for a full lab.")
@click.argument("argv", nargs=-1, type=click.UNPROCESSED, required=True)
def run_command(
    omnibase_path: Path | None,
    bus: BusKind,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
    repo: str,
    sha: str,
    lane: str,
    kind: str,
    timeout_seconds: int,
    need_tools: tuple[str, ...],
    only_host: str | None,
    avoid_hosts: set[str],
    read_only: bool,
    max_load_per_core: float | None,
    gib: float | None,
    need_test_env: bool,
    window: float,
    dry_run: bool,
    wait_seconds: int | None,
    argv: tuple[str, ...],
) -> None:
    """Place one heavy command on the pool host with the most free capacity,
    send it over the bus, and wait for its receipt."""
    words = list(argv[1:] if argv and argv[0] == "--" else argv)
    if not words:
        raise click.UsageError("no command after --")
    if "/" not in repo:
        raise click.UsageError("--repo must be owner/name")

    err = partial(click.echo, err=True)

    async def main() -> int:
        async with open_lab_run_bus(
            bus=bus,
            lane=bus_lane,
            kafka_bootstrap=kafka_bootstrap,
            omni_home=omnibase_path,
        ) as opened:
            waiter = HandlerLabUnitWaitEffect()
            caller = LabWorkCaller(waiter.listen(opened))
            await caller.start()
            try:
                await caller.collect(window or 2 * caller.topics.cadence_seconds + 2)
                place = partial(
                    caller.place,
                    max_load_per_core=max_load_per_core,
                    min_free_bytes=None if gib is None else int(gib * 1024**3),
                    test_environment_repo=repo if need_test_env else "",
                    need_tools=need_tools,
                    only_host=only_host,
                    avoid_hosts=tuple(sorted(avoid_hosts)),
                    read_only=read_only,
                    repo=repo,
                    kind=kind,
                )
                waiter.serving(caller, HandlerNodeLabUnitWait().handle, err, place)
                asked = {"wait_asked": wait_seconds, "dry_run": dry_run}
                outcome = await waiter.handle(
                    ModelLabUnitPlaceRequest(need_tools=need_tools, **asked)
                )
                if outcome.step is not EnumLabUnitWaitStep.SEND:
                    return unsent_exit(
                        outcome, err, EXIT_NO_HOST, EXIT_NO_ADVERTISEMENT
                    )
                request = ModelLabWorkUnitRequest(
                    work_unit_id=f"lw-{uuid.uuid4().hex[:16]}",
                    target_host=outcome.placement.host_name,
                    repo=repo,
                    commit_sha=sha,
                    argv=words,
                    kind=cast(WorkKind, kind),
                    timeout_seconds=timeout_seconds,
                    lane=lane,
                    need_tools=list(need_tools),
                )
                err(f"lab-work: sent {request.work_unit_id} to {request.target_host}")
                receipt = await caller.dispatch(request)
            finally:
                await caller.stop()
        return report_receipt(receipt, click.echo, err, EXIT_NOT_RUN)

    try:
        code = asyncio.run(main())
    except LabRunBusError as exc:
        raise click.ClickException(f"bus: {exc}") from exc
    sys.exit(code)


lab_work_group.add_command(judge_command)


# ``python -m omnimarket.lab_work.cli``: the same group without the onex CLI.
if __name__ == "__main__":
    lab_work_group()
