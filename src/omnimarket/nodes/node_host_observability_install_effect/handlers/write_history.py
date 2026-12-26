# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep a history of who reads and writes a lab host's disks (OMN-28167).

Two readings, neither needing a new package. The kernel's cgroup ``io.stat`` holds the bytes each service, scope and
pod has read from and written to each disk; it is readable by any user. A ``bpftrace`` probe on ``fsync`` and ``fdatasync`` names
the process that waited longer than the settings store's limit for one; it needs ``sudo -n``. Both are written as a
file the host exporter's textfile collector reads, so the existing Prometheus keeps them for its retention time.

Not covered: a slice the kernel gives no ``io.stat`` is counted under its parent, and synced writes made by
``O_SYNC``, ``O_DSYNC``, ``msync`` or ``sync_file_range`` are not timed.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.models.overlay_documents.model_host_write_history_overlay import (
    ModelHostWriteHistoryOverlay,
)

OVERLAY_ID = "host_write_history"
TEXTFILE_NAME = "onex_write_history.prom"
_LONG_ID = re.compile(r"([0-9a-f]{12})[0-9a-f]{52}")
_SLOW = re.compile(
    r"^SLOWSYNC ms=(?P<ms>\d+) pid=(?P<pid>\d+) comm=(?P<comm>.*?) cgroup=(?P<cgroup>.*)$"
)


@dataclass(frozen=True)
class UnitWrite:
    """The bytes and requests one cgroup has written to and read from one disk since it was created."""

    unit: str
    device: str
    bytes_written: int
    writes: int
    bytes_read: int = 0
    reads: int = 0


@dataclass(frozen=True)
class SlowSync:
    """One synced write that took longer than the limit."""

    milliseconds: int
    pid: int
    comm: str
    unit: str


def load_history_settings(
    environ: Mapping[str, str], store: ProtocolOverlayStore | None = None
) -> tuple[int, int]:
    """``(interval_seconds, slow_sync_ms)``; ValueError when the settings store holds no value for one of them."""
    chosen = store if store is not None else resolve_declared_overlay_store(environ)
    document = load_store_setting(
        OVERLAY_ID,
        ModelHostWriteHistoryOverlay,
        environ,
        store=chosen,
        default=ModelHostWriteHistoryOverlay(),
    )
    if document.interval_seconds is None or document.slow_sync_ms is None:
        raise ValueError(
            f"the settings store holds no {OVERLAY_ID} interval_seconds and slow_sync_ms"
        )
    return document.interval_seconds, document.slow_sync_ms


def device_names(diskstats: str) -> dict[str, str]:
    """``major:minor`` -> disk name, from the text of ``/proc/diskstats``."""
    rows = (line.split() for line in diskstats.splitlines())
    return {f"{row[0]}:{row[1]}": row[2] for row in rows if len(row) > 2}


def container_names(container_log_directory: Path) -> dict[str, str]:
    """Container id -> ``namespace/pod/container``, from the kubelet's log links, which any user may list."""
    try:
        entries = os.listdir(container_log_directory)
    except OSError:
        return {}
    found: dict[str, str] = {}
    for entry in entries:
        parts = entry.removesuffix(".log").split("_", 2)
        if len(parts) == 3:
            container, _, identifier = parts[2].rpartition("-")
            found[identifier] = f"{parts[1]}/{parts[0]}/{container}"
    return found


def unit_name(relative: str, containers: Mapping[str, str]) -> str:
    """A cgroup's path as a short label: a pod's container by name, other container ids cut to twelve characters."""
    found = _LONG_ID.search(relative)
    if found and found.group(0) in containers:
        return f"pod/{containers[found.group(0)]}"
    return _LONG_ID.sub(r"\1", relative)


def collect_unit_writes(
    cgroup_root: Path, devices: Mapping[str, str], containers: Mapping[str, str]
) -> list[UnitWrite]:
    """Every cgroup below the root that has read or written a disk. A parent's figure includes its children's."""
    found: list[UnitWrite] = []
    for directory, _, files in os.walk(cgroup_root):
        if "io.stat" not in files or Path(directory) == cgroup_root:
            continue
        try:
            text = Path(directory, "io.stat").read_text(encoding="ascii")
        except OSError:
            continue  # the cgroup ended between the listing and the read
        unit = unit_name(str(Path(directory).relative_to(cgroup_root)), containers)
        for line in text.splitlines():
            device, *pairs = line.split()
            values = dict(pair.split("=", 1) for pair in pairs)
            written = int(values.get("wbytes", 0))
            read = int(values.get("rbytes", 0))
            if written or read:
                found.append(
                    UnitWrite(
                        unit,
                        devices.get(device, device),
                        written,
                        int(values.get("wios", 0)),
                        read,
                        int(values.get("rios", 0)),
                    )
                )
    return found


def slow_sync_program(slow_sync_ms: int) -> str:
    """The ``bpftrace`` program that prints one ``SLOWSYNC`` line per synced write over the limit."""
    enter = (
        "tracepoint:syscalls:sys_enter_fsync, tracepoint:syscalls:sys_enter_fdatasync"
    )
    leave = "tracepoint:syscalls:sys_exit_fsync, tracepoint:syscalls:sys_exit_fdatasync"
    return (
        f"{enter} {{ @start[tid] = nsecs; }}\n"
        f"{leave} /@start[tid]/ {{\n"
        "  $ms = (nsecs - @start[tid]) / 1000000;\n"
        f"  if ($ms > {int(slow_sync_ms)}) {{\n"
        '    printf("SLOWSYNC ms=%llu pid=%d comm=%s cgroup=%s\\n", $ms, pid, comm, cgroup_path(cgroup));\n'
        "  }\n"
        "  delete(@start[tid]);\n"
        "}\n"
        "END { clear(@start); }\n"
    )


def parse_slow_sync(line: str, containers: Mapping[str, str]) -> SlowSync | None:
    """One probe line as a :class:`SlowSync`; None for any other line."""
    found = _SLOW.match(line.strip())
    if not found:
        return None
    cgroup = found["cgroup"].removeprefix("unified:").strip("/")
    return SlowSync(
        int(found["ms"]),
        int(found["pid"]),
        found["comm"],
        unit_name(cgroup, containers),
    )


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def render_textfile(
    writes: list[UnitWrite],
    slow: Mapping[tuple[str, str], tuple[int, int]],
    probe_running: bool,
) -> str:
    """The exporter textfile: cumulative bytes and requests per unit, and the slow synced writes seen so far."""
    lines: list[str] = []
    for metric, field in (
        ("onex_unit_written_bytes_total", "bytes_written"),
        ("onex_unit_writes_total", "writes"),
        ("onex_unit_read_bytes_total", "bytes_read"),
        ("onex_unit_reads_total", "reads"),
    ):
        lines.append(f"# TYPE {metric} counter")
        lines += [
            f'{metric}{{unit="{_label(w.unit)}",device="{w.device}"}} {getattr(w, field)}'
            for w in writes
        ]
    lines.append("# TYPE onex_slow_sync_total counter")
    lines += [
        f'onex_slow_sync_total{{unit="{_label(unit)}",comm="{_label(comm)}"}} {count}'
        for (unit, comm), (count, _) in sorted(slow.items())
    ]
    lines.append("# TYPE onex_slow_sync_worst_milliseconds gauge")
    lines += [
        f'onex_slow_sync_worst_milliseconds{{unit="{_label(unit)}",comm="{_label(comm)}"}} {worst}'
        for (unit, comm), (_, worst) in sorted(slow.items())
    ]
    lines.append("# TYPE onex_slow_sync_probe_running gauge")
    lines.append(f"onex_slow_sync_probe_running {int(probe_running)}")
    return "\n".join(lines) + "\n"


def write_textfile(directory: Path, text: str) -> None:
    """Replace the textfile whole, so the exporter never reads half of one."""
    partial = directory / f".{TEXTFILE_NAME}.partial"
    partial.write_text(text, encoding="utf-8")
    partial.replace(directory / TEXTFILE_NAME)


def record(
    *,
    textfile_directory: Path,
    interval_seconds: int,
    slow_sync_ms: int,
    cgroup_root: Path = Path("/sys/fs/cgroup"),
    diskstats: Path = Path("/proc/diskstats"),
    container_log_directory: Path = Path("/var/log/containers"),
) -> int:
    """Run until the probe ends; a probe that ends is a failure, so the unit restarts and says so."""
    probe = subprocess.Popen(
        ["sudo", "-n", "bpftrace", "-B", "line", "-e", slow_sync_program(slow_sync_ms)],
        stdout=subprocess.PIPE,
        text=True,
    )
    slow: dict[tuple[str, str], tuple[int, int]] = {}
    lock = threading.Lock()

    def follow() -> None:
        assert probe.stdout is not None
        for line in probe.stdout:
            event = parse_slow_sync(line, container_names(container_log_directory))
            if event is None:
                continue
            with lock:
                count, worst = slow.get((event.unit, event.comm), (0, 0))
                slow[(event.unit, event.comm)] = (
                    count + 1,
                    max(worst, event.milliseconds),
                )
            sys.stdout.write(
                f"slow synced write: {event.milliseconds} ms comm={event.comm} pid={event.pid} unit={event.unit}\n"
            )
            sys.stdout.flush()

    threading.Thread(target=follow, daemon=True).start()
    while True:
        running = probe.poll() is None
        writes = collect_unit_writes(
            cgroup_root,
            device_names(diskstats.read_text(encoding="ascii")),
            container_names(container_log_directory),
        )
        with lock:
            text = render_textfile(writes, slow, running)
        write_textfile(textfile_directory, text)
        if not running:
            sys.stderr.write(
                f"the synced write probe ended (exit {probe.returncode})\n"
            )
            return 1
        time.sleep(interval_seconds)


def run_recorder(textfile_directory: Path, environ: Mapping[str, str]) -> int:
    """Read the two settings and record; exit 3 when a setting cannot be read."""
    try:
        interval_seconds, slow_sync_ms = load_history_settings(environ)
    except Exception as exc:  # an unread setting stops the recorder, never a default
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3
    return record(
        textfile_directory=textfile_directory,
        interval_seconds=interval_seconds,
        slow_sync_ms=slow_sync_ms,
    )


def render_unit(
    *, python: str, textfile_directory: str, environment: Mapping[str, str]
) -> str:
    """The systemd user service that keeps the recorder running."""
    module = __package__.rsplit(".", 1)[0]
    lines = "".join(
        f"Environment={key}={value}\n" for key, value in sorted(environment.items())
    )
    return (
        "# Rendered by the host observability node (record-unit). Rollback: disable --now, then remove this file.\n"
        "[Unit]\nDescription=ONEX disk write history recorder\n"
        "\n[Service]\nType=simple\n"
        f"{lines}"
        f"ExecStart={python} -m {module} record --textfile-directory {textfile_directory}\n"
        "Restart=always\nRestartSec=30\nNice=5\n"
        "\n[Install]\nWantedBy=default.target\n"
    )
