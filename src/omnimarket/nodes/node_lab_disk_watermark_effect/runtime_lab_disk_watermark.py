# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line of the watermark node: ``run`` one reading, a ``schedule`` verb, or the ``drill``.

``run`` exits 0 at ``ok`` and ``warn``, 2 at ``page`` (the service fails, the journal holds a PAGE line),
3 when the overlay or request is unusable and 4 when the host disk reading ended in its typed failure event (the
reading file is already written, and the journal holds a READING-FAILED line naming the reason).
``drill`` makes three disk faults on a small volume and a timer of its own, and exits 1 when the alarm missed one of them.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Never

import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.model_host_disk_reading import (
    ModelHostDiskReadFailed,
)
from omnimarket.models.model_volume_floor import (
    SYSTEM_VOLUME,
    VolumeFloorsReader,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
    ChannelFromSlackApi,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_drill import (
    DiskAlarmDrill,
    load_drill,
    runner,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    WatermarkRefusalError,
    drill_floors,
    host_row,
    load_overlay,
    load_schedule,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelDiskAlarm,
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkOverlay,
    ModelLabDiskWatermarkRequest,
    ModelLabDiskWatermarkSchedule,
    ModelLabDiskWatermarkScheduleResult,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.watermark_schedule import (
    WatermarkScheduler,
)

EXIT_MISSED = 1
EXIT_PAGE = 2
EXIT_INDETERMINATE = 3
EXIT_READING_FAILED = 4


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise ValueError(f"unknown argument: {message}")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="node_lab_disk_watermark_effect", description=__doc__)
    commands = parser.add_subparsers(
        dest="command", required=True, parser_class=_Parser
    )
    run = commands.add_parser("run")
    run.add_argument("--host", required=True)
    run.add_argument("--overlay", default="")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument(
        "--budget-seconds",
        type=float,
        help="class scan budget in seconds (default: the contract's share of the unit start timeout, 0 disables it)",
    )
    drill = commands.add_parser("drill")
    drill.add_argument("--host", required=True)
    drill.add_argument("--overlay", default="")
    verbs = commands.add_parser("schedule").add_subparsers(
        dest="verb", required=True, parser_class=_Parser
    )
    verbs.add_parser("check").add_argument("--overlay", default="")
    install = verbs.add_parser("install")
    install.add_argument("--host", required=True)
    install.add_argument("--python", type=Path, default=Path(sys.executable))
    install.add_argument("--source-root", required=True, type=Path)
    install.add_argument("--overlay", required=True, type=Path)
    install.add_argument("--workspace-root", required=True, type=Path)
    install.add_argument("--workspace-config-root", required=True, type=Path)
    install.add_argument("--dry-run", action="store_true")
    for verb in ("status", "run-now", "uninstall"):
        verbs.add_parser(verb)
    return parser


def main(argv: Sequence[str]) -> int:
    try:
        args = _parser().parse_args(list(argv))
        if args.command == "run":
            return _run(args)
        if args.command == "drill":
            return _drill(args)
        return _schedule(args)
    except (
        NodeOverlayError,
        ValidationError,
        WatermarkRefusalError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
        yaml.YAMLError,
    ) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return EXIT_INDETERMINATE


def _read(
    request: ModelLabDiskWatermarkRequest, floors: VolumeFloorsReader | None = None
) -> ModelLabDiskWatermarkGrowthReading:
    """One reading with the real alert channel, for the scheduled run and the drill."""
    return HandlerLabDiskWatermark(
        open_channel=ChannelFromSlackApi, floors=floors
    ).handle(request)


def _drill(args: argparse.Namespace) -> int:
    settings = load_drill()

    def alarms(host_name: str, overlay_file: str) -> tuple[ModelDiskAlarm, ...]:
        request = ModelLabDiskWatermarkRequest(
            host_name=host_name, overlay_file=overlay_file
        )
        return _read(request, drill_floors(host_name, settings.floor_mib)).disk_alarms

    row = host_row(load_overlay(args.overlay), args.host)
    result = DiskAlarmDrill(settings, alarms, runner(settings)).drill(row)
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.passed else EXIT_MISSED


def _run(args: argparse.Namespace) -> int:
    budget_seconds: float | None = args.budget_seconds
    if budget_seconds is None:
        schedule = load_schedule()
        budget_seconds = (
            schedule.scan_budget_percent / 100 * schedule.timeout_start_seconds
        )
    reading = _read(
        ModelLabDiskWatermarkRequest(
            host_name=args.host,
            overlay_file=args.overlay,
            dry_run=args.dry_run,
            budget_seconds=budget_seconds or None,
        )
    )
    sys.stdout.write(reading.model_dump_json() + "\n")
    # Every fault is reported: a full volume used to hide a dead cleanup unit behind it (OMN-28171).
    code = 0
    if reading.paged:
        # A paged reading lists its paged volumes first, the one with the least free space ahead.
        worst = reading.volumes[0]
        floor_gb = (
            reading.system_free_floor_gb
            if worst.path == SYSTEM_VOLUME
            else reading.free_floor_gb
        )
        sys.stderr.write(
            f"PAGE {reading.host_name}: {worst.path} {worst.free_bytes} bytes free, "
            f"below the {floor_gb:g} GiB free space floor\n"
        )
        code = EXIT_PAGE
    if reading.growth_paged:
        timed = [
            (item.hours_to_floor, item)
            for item in reading.growth
            if item.hours_to_floor is not None
        ]
        volume = min(timed, key=lambda pair: pair[0])[1]
        sys.stderr.write(
            f"PAGE-GROWTH {reading.host_name}: {volume.path} loses "
            f"{volume.free_gb_per_hour:.1f} GB an hour, {volume.hours_to_floor:.1f} "
            f"hours to the {reading.free_floor_gb:g} GiB floor\n"
        )
        code = EXIT_PAGE
    if reading.inode_alarms:
        for alarm in reading.inode_alarms:
            sys.stderr.write(
                f"PAGE-INODES {alarm.host_name}: {alarm.path} {alarm.free_percent}% inodes free, "
                f"below {alarm.threshold_percent:g}%, owner={alarm.owner}, "
                f"rows written={alarm.written}{': ' + alarm.note if alarm.note else ''}\n"
            )
        code = EXIT_PAGE
    if reading.dead_cleanup_units:
        for dead in reading.dead_cleanup_units:
            sys.stderr.write(
                f"PAGE-CLEANUP-UNITS {reading.host_name}: {dead.unit} ({', '.join(dead.reasons)})\n"
            )
        code = EXIT_PAGE
    for raised in reading.disk_alarms:
        sys.stderr.write(
            f"DISK-ALARM {raised.key}: row written={raised.written}{': ' + raised.note if raised.note else ''}; {raised.text}\n"
        )
        code = EXIT_PAGE
    if isinstance(reading.host_disk, ModelHostDiskReadFailed):
        failed = reading.host_disk
        sys.stderr.write(
            f"READING-FAILED {failed.host_name}: {failed.reason}: {failed.detail}\n"
        )
        return code or EXIT_READING_FAILED
    return code


def _schedule(args: argparse.Namespace) -> int:
    if args.verb == "check":
        overlay = load_overlay(args.overlay)
        for row in overlay.hosts:
            host_row(overlay, row.name)
        sys.stdout.write(f"OK {len(overlay.hosts)} hosts, each with a watermark row\n")
        return 0
    schedule = load_schedule()
    install_overlay: ModelLabDiskWatermarkOverlay | None = None
    if args.verb == "install":
        install_overlay = load_overlay(str(args.overlay))
        host_row(install_overlay, args.host)
        if install_overlay.reading is not None:
            # the reading's interval is the overlay's: a value of the host's reading, never of the node
            # rebuilt, not copied: an interval the run cannot end within is refused (a ValidationError)
            schedule = ModelLabDiskWatermarkSchedule.model_validate(
                {
                    **schedule.model_dump(),
                    "interval_seconds": install_overlay.reading.interval_seconds,
                }
            )
    ledger_append_command = ""
    if install_overlay is not None and install_overlay.reading is not None:
        # the inode alarm's ledger route: the bus append command on the lane the host's reading already publishes to
        ledger_append_command = (
            f"{args.python} -m omnimarket.work_ledger_bus.cli append "
            f"--bus-lane {install_overlay.reading.bus_lane} --omnibase-path {args.workspace_root}"
        )
    scheduler = WatermarkScheduler(schedule=schedule, home=Path.home())
    result: ModelLabDiskWatermarkScheduleResult
    if args.verb == "install":
        result = scheduler.install(
            args.host,
            python=args.python,
            source_root=args.source_root,
            overlay_file=args.overlay,
            workspace_root=args.workspace_root,
            workspace_config_root=args.workspace_config_root,
            dry_run=args.dry_run,
            ledger_append_command=ledger_append_command,
        )
    elif args.verb == "status":
        result = scheduler.status()
    elif args.verb == "run-now":
        result = scheduler.run_now()
    else:
        result = scheduler.uninstall()
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    return result.exit_code
