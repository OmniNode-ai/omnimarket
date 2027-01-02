# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who writes to the host's physical disks, read once a minute.

``disk_writers_pass`` is the one-minute unit's pass: it reads the limits from the node's contract ``config`` and
hands them to the handler in the request, so the handler loads nothing itself.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import socket
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)

from ..models.model_host_disk_writers import (
    ModelHostDiskWrite,
    ModelHostDiskWritersReading,
    ModelHostDiskWritersRequest,
)

SERIES_FILE = "disk_writers.jsonl"
COUNTERS_FILE = "disk_counters.json"
PROBE_FLAG = "--probe"
NODE_PACKAGE = "omnimarket.nodes.node_host_thermal_observe_effect"


def _delta(current: int, previous: int | None) -> int:
    if previous is None or current < previous:
        return current
    return current - previous


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


class HandlerHostDiskWriters:
    """One reading of the bytes written since the previous one, per disk, cgroup and process group."""

    def _read_disks(
        self, request: ModelHostDiskWritersRequest
    ) -> tuple[dict[str, int], set[str], bool]:
        disks: dict[str, int] = {}
        devs: set[str] = set()
        try:
            entries = sorted(request.block_root.iterdir(), key=lambda p: p.name)
        except OSError:
            return disks, devs, False
        for entry in entries:
            try:
                if not entry.is_dir() or not (entry / "device").exists():
                    continue
                fields = (entry / "stat").read_text(encoding="utf-8").split()
                sectors = int(fields[6])
                dev = (entry / "dev").read_text(encoding="utf-8").strip()
            except (OSError, ValueError, IndexError):
                continue
            disks[entry.name] = sectors * request.sector_bytes
            if dev:
                devs.add(dev)
        return disks, devs, bool(disks)

    def _read_cgroups(
        self, request: ModelHostDiskWritersRequest, devs: set[str]
    ) -> tuple[dict[str, int], bool]:
        cgroups: dict[str, int] = {}
        any_readable = False
        for dirpath, _dirnames, filenames in os.walk(request.cgroup_root):
            if "io.stat" not in filenames:
                continue
            try:
                text = Path(dirpath, "io.stat").read_text(encoding="utf-8")
            except OSError:
                continue
            any_readable = True
            total = 0
            for line in text.splitlines():
                parts = line.split()
                if not parts or parts[0] not in devs:
                    continue
                for token in parts[1:]:
                    if token.startswith("wbytes="):
                        with contextlib.suppress(ValueError):
                            total += int(token.split("=", 1)[1])
            rel = Path(dirpath).relative_to(request.cgroup_root)
            cgroups["." if str(rel) == "." else rel.as_posix()] = total
        return cgroups, any_readable

    def _read_processes(
        self, request: ModelHostDiskWritersRequest
    ) -> dict[str, list[Any]]:
        processes: dict[str, list[Any]] = {}
        try:
            entries = sorted(request.proc_root.iterdir(), key=lambda p: p.name)
        except OSError:
            return processes
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                write_bytes = 0
                for line in (entry / "io").read_text(encoding="utf-8").splitlines():
                    if line.startswith("write_bytes:"):
                        write_bytes = int(line.split(":", 1)[1].strip())
                        break
                else:
                    continue
                stat_text = (entry / "stat").read_text(encoding="utf-8")
                starttime = stat_text.rsplit(")", 1)[1].split()[19]
                cgroup = "."
                for line in (entry / "cgroup").read_text(encoding="utf-8").splitlines():
                    if line.startswith("0::"):
                        value = line[3:].lstrip("/")
                        cgroup = value if value else "."
                        break
                else:
                    continue
                comm = (entry / "comm").read_text(encoding="utf-8").strip()
            except (OSError, ValueError, IndexError):
                continue
            processes[f"{entry.name}:{starttime}"] = [write_bytes, cgroup, comm]
        return processes

    def _cgroup_commands(
        self, request: ModelHostDiskWritersRequest, key: str
    ) -> tuple[str, ...]:
        # The root cgroup holds kernel threads whose names say nothing about who wrote.
        if key == ".":
            return ()
        try:
            pids = (
                (request.cgroup_root / key / "cgroup.procs")
                .read_text(encoding="utf-8")
                .split()
            )
        except OSError:
            return ()
        commands: list[str] = []
        for pid in pids:
            try:
                comm = (
                    (request.proc_root / pid / "comm")
                    .read_text(encoding="utf-8")
                    .strip()
                )
            except OSError:
                continue
            if comm and comm not in commands:
                commands.append(comm)
        return tuple(commands[: request.commands_kept])

    def handle(
        self, request: ModelHostDiskWritersRequest
    ) -> ModelHostDiskWritersReading:
        observed_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        disks, devs, disks_ok = self._read_disks(request)
        cgroups, cgroups_ok = self._read_cgroups(request, devs)
        processes = self._read_processes(request)
        errors: list[str] = []
        if not disks_ok:
            errors.append("no physical disk readable")
        if not cgroups_ok:
            errors.append("no cgroup io.stat readable")
        previous: dict[str, Any] | None = None
        try:
            parsed = json.loads(
                (request.state_dir / COUNTERS_FILE).read_text(encoding="utf-8")
            )
            if isinstance(parsed, dict) and isinstance(parsed.get("observed_at"), str):
                previous = parsed
        except (OSError, ValueError):
            previous = None
        if previous is None:
            errors.append("no previous reading")
            reading = ModelHostDiskWritersReading(
                observed_at=observed_at,
                host=request.host,
                interval_s=None,
                errors=tuple(errors),
            )
        else:
            try:
                interval_s = (
                    datetime.strptime(observed_at, "%Y-%m-%dT%H:%M:%SZ")
                    - datetime.strptime(
                        str(previous["observed_at"]), "%Y-%m-%dT%H:%M:%SZ"
                    )
                ).total_seconds()
            except (ValueError, KeyError):
                interval_s = None
            prev_disks = _mapping(previous.get("disks"))
            prev_cgroups = _mapping(previous.get("cgroups"))
            prev_processes = _mapping(previous.get("processes"))
            disk_entries = tuple(
                ModelHostDiskWrite(
                    name=name, bytes_written=_delta(disks[name], prev_disks.get(name))
                )
                for name in sorted(disks)
            )
            deltas = {
                name: _delta(value, prev_cgroups.get(name))
                for name, value in cgroups.items()
            }

            def _nearest_ancestor(name: str) -> str:
                parts = name.split("/") if name != "." else []
                for i in range(len(parts) - 1, -1, -1):
                    candidate = "/".join(parts[:i]) if i else "."
                    if candidate in deltas:
                        return candidate
                return ""

            child_sums: dict[str, int] = {}
            for name, delta in deltas.items():
                ancestor = _nearest_ancestor(name)
                if ancestor:
                    child_sums[ancestor] = child_sums.get(ancestor, 0) + delta
            exclusive: list[tuple[str, int]] = []
            for name, delta in deltas.items():
                value = max(0, delta - child_sums.get(name, 0))
                if value > 0:
                    exclusive.append((name, value))
            exclusive.sort(key=lambda item: (-item[1], item[0]))
            cgroup_entries = tuple(
                ModelHostDiskWrite(
                    name=name,
                    bytes_written=value,
                    commands=self._cgroup_commands(request, name),
                )
                for name, value in exclusive[: request.writers_kept]
            )
            current_by_cgroup: dict[str, int] = {}
            for proc in processes.values():
                cgroup = str(proc[1])
                current_by_cgroup[cgroup] = current_by_cgroup.get(cgroup, 0) + int(
                    proc[0]
                )
            previous_by_cgroup: dict[str, int] = {}
            for seen in prev_processes.values():
                if isinstance(seen, (list, tuple)) and len(seen) >= 2:
                    cgroup = str(seen[1])
                    previous_by_cgroup[cgroup] = previous_by_cgroup.get(
                        cgroup, 0
                    ) + int(seen[0])
            groups: list[tuple[str, int]] = []
            for name, total in current_by_cgroup.items():
                value = max(0, total - previous_by_cgroup.get(name, 0))
                if value > 0:
                    groups.append((name, value))
            groups.sort(key=lambda item: (-item[1], item[0]))
            process_entries: list[ModelHostDiskWrite] = []
            for name, value in groups[: request.writers_kept]:
                ranked: list[tuple[int, str, str]] = []
                for key, proc in processes.items():
                    if str(proc[1]) != name:
                        continue
                    prev = prev_processes.get(key)
                    delta = (
                        int(proc[0]) - int(prev[0])
                        if isinstance(prev, (list, tuple)) and len(prev) >= 1
                        else int(proc[0])
                    )
                    if delta > 0:
                        ranked.append((delta, key, str(proc[2])))
                ranked.sort(key=lambda item: (-item[0], item[1]))
                commands: list[str] = []
                for _delta_value, _key, comm in ranked:
                    if comm and comm not in commands:
                        commands.append(comm)
                process_entries.append(
                    ModelHostDiskWrite(
                        name=name,
                        bytes_written=value,
                        commands=tuple(commands[: request.commands_kept]),
                    )
                )
            reading = ModelHostDiskWritersReading(
                observed_at=observed_at,
                host=request.host,
                interval_s=interval_s,
                disks=disk_entries,
                cgroups=cgroup_entries,
                processes=tuple(process_entries),
                errors=tuple(errors),
            )
        if not request.dry_run:
            request.state_dir.mkdir(parents=True, exist_ok=True)
            line = reading.model_dump_json() + "\n"
            series_path = request.state_dir / SERIES_FILE
            try:
                current_size = series_path.stat().st_size
            except OSError:
                current_size = 0
            if (
                current_size + len(line.encode("utf-8")) > request.series_max_bytes
                and series_path.exists()
            ):
                os.replace(series_path, request.state_dir / (SERIES_FILE + ".1"))
            with series_path.open("a", encoding="utf-8") as handle:
                handle.write(line)
            counters = {
                "observed_at": observed_at,
                "disks": disks,
                "cgroups": cgroups,
                "processes": processes,
            }
            temp_path = request.state_dir / (COUNTERS_FILE + ".tmp")
            temp_path.write_text(json.dumps(counters), encoding="utf-8")
            os.replace(temp_path, request.state_dir / COUNTERS_FILE)
        return reading


def disk_writers_pass(
    handler: HandlerHostDiskWriters, argv: Sequence[str] | None = None
) -> int:
    """The unit's pass: one reading into ``--state-dir``; ``--probe`` reads and writes nothing."""
    parser = argparse.ArgumentParser(prog="onex-host-disk-writers")
    parser.add_argument(PROBE_FLAG, action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--host", default=socket.gethostname())
    add_tick_arguments(parser)
    args = parser.parse_args(argv)
    if args.probe:
        sys.stdout.write(json.dumps({"status": "probe_ok"}) + "\n")
        return 0
    if args.state_dir is None:
        sys.stderr.write("--state-dir is required\n")
        return 2
    contract = resources.files(NODE_PACKAGE).joinpath("contract.yaml")
    limits = yaml.safe_load(contract.read_text(encoding="utf-8"))["config"]
    reading = handler.handle(
        ModelHostDiskWritersRequest.model_validate(
            {
                **limits,
                "host": args.host,
                "state_dir": args.state_dir,
                "dry_run": args.dry_run,
            }
        )
    )
    code = (
        3
        if (
            "no physical disk readable" in reading.errors
            or "no cgroup io.stat readable" in reading.errors
        )
        else 0
    )
    line: dict[str, object] = {
        "status": "ok" if code == 0 else "undone",
        "host": reading.host,
        "observed_at": reading.observed_at,
        "interval_s": reading.interval_s,
        "top_cgroup": reading.cgroups[0].name if reading.cgroups else None,
        "top_process": reading.processes[0].name if reading.processes else None,
        "errors": list(reading.errors),
    }
    if not args.dry_run:
        write_tick_heartbeat(args.state_dir, code=code, line=line)
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    return code
