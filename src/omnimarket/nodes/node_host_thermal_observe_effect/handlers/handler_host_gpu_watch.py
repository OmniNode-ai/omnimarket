# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Watch every NVIDIA GPU on the host: power, heat, link state, Xid events, and Xid 79 alarm."""

from __future__ import annotations

import copy
import json
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from importlib import resources
from itertools import pairwise
from pathlib import Path
from typing import Protocol

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.tick_unit_arguments import write_tick_heartbeat
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import load_overlay
from omnimarket.nodes.node_lab_alarm_deliver_effect.runtime_lab_alarm_deliver import (
    build_handler,
)

from ..models.model_host_gpu_watch import (
    ModelGpuCardSample,
    ModelGpuXidEvent,
    ModelHostGpuWatchRequest,
    ModelHostGpuWatchResult,
)


class AlarmPort(Protocol):
    """Alarm delivery port."""

    def raised(self, subject: str, detail: str) -> str: ...
    def cleared(self, subject: str, detail: str) -> str: ...


_XID_RE = re.compile(r"NVRM: Xid \((?:PCI:)?([0-9A-Fa-f:.]+)\): (\d+)")
_SMI_QUERY = (
    "index,pci.bus_id,name,temperature.gpu,temperature.memory,"
    "power.draw,power.limit,pstate,fan.speed,utilization.gpu,"
    "memory.used,clocks_event_reasons.active"
)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _records(path: Path) -> list[dict[str, object]]:
    """The JSON lines of a file; a line a power loss cut off is skipped."""
    records: list[dict[str, object]] = []
    for line in (_read(path) or "").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _float_or_none(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _int_or_none(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _normalise_pci(raw: str) -> str:
    """00000000:01:00.0 -> 0000:01:00.0 lowercase."""
    raw = raw.lower().strip()
    parts = raw.split(":")
    if len(parts) == 3 and len(parts[0]) == 8:
        parts[0] = parts[0][-4:]
    return ":".join(parts)


CONDITION = "gpu_xid79"


@lru_cache(maxsize=1)
def _parsed_config() -> dict[str, float]:
    text = (
        resources.files("omnimarket.nodes.node_host_thermal_observe_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["config"]["gpu_watch"])


def gpu_watch_config() -> dict[str, float]:
    """The node contract's ``config.gpu_watch`` block, a copy per caller."""
    return copy.deepcopy(_parsed_config())


def _deliver(request: ModelLabAlarmDeliveryRequest) -> str:
    result = build_handler(load_overlay()).handle(request)
    return "; ".join(d.failure for d in result.deliveries if d.failure)


class DeliveryGpuAlarm:
    """The ``gpu_xid79`` condition over node_lab_alarm_deliver_effect, one subject per host and card."""

    def __init__(
        self, deliver: Callable[[ModelLabAlarmDeliveryRequest], str] = _deliver
    ) -> None:
        self._deliver = deliver

    def _send(self, request: ModelLabAlarmDeliveryRequest) -> str:
        try:
            return self._deliver(request)
        except Exception as exc:  # any failure of the path: the alarm did not get out
            return type(exc).__name__

    @staticmethod
    def _correlation(subject: str) -> str:
        return f"gpu-watch-{subject}-{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"

    def raised(self, subject: str, detail: str) -> str:
        return self._send(
            ModelLabAlarmDeliveryRequest(
                correlation_id=self._correlation(subject),
                condition=CONDITION,
                outcome=EnumDeliveryCondition.ALARM,
                alarms=(
                    ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail),
                ),
                evidence=detail,
            )
        )

    def cleared(self, subject: str, detail: str) -> str:
        return self._send(
            ModelLabAlarmDeliveryRequest(
                correlation_id=self._correlation(subject),
                condition=CONDITION,
                outcome=EnumDeliveryCondition.OK,
                recovery_detail=detail,
                evidence=detail,
            )
        )


@dataclass
class GpuWatchPorts:
    """What the watcher reads and writes through; a test registers its own in the container."""

    sys_root: Path = Path("/sys")
    proc_root: Path = Path("/proc")
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    alarm: AlarmPort | None = field(default_factory=DeliveryGpuAlarm)
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    config: Mapping[str, float] = field(default_factory=gpu_watch_config)


def gpu_watch_ports(container: ModelONEXContainer) -> GpuWatchPorts:
    """The ports registered in the container, else the host's own."""
    registered: GpuWatchPorts | None = container.get_service_optional(GpuWatchPorts)
    return registered or GpuWatchPorts()


class HandlerHostGpuWatch:
    """Watch GPUs on the host, record Xid events, and alarm on Xid 79."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container
        self._journal_epoch: int | None = None
        self._ports: GpuWatchPorts | None = None

    @property
    def _io(self) -> GpuWatchPorts:
        if self._ports is None:
            self._ports = gpu_watch_ports(self._container)
        return self._ports

    def _limit(self, name: str) -> float:
        return float(self._io.config[name])

    def handle(self, request: ModelHostGpuWatchRequest) -> ModelHostGpuWatchResult:
        """``request.samples`` samples one interval apart, or samples until the unit is stopped (None)."""
        if request.probe:
            sys.stdout.write(json.dumps({"status": "probe_ok"}) + "\n")
            return ModelHostGpuWatchResult("", request.host, (), (), "ok", "", ())
        beat_at: float | None = None
        taken = 0
        while True:
            started = self._io.clock()
            result = self._sample(request)
            taken += 1
            if not request.dry_run and (
                beat_at is None or started - beat_at >= self._limit("heartbeat_every_s")
            ):
                write_tick_heartbeat(
                    request.state_dir, code=result.exit_code, line=_line(result)
                )
                beat_at = started
            if request.samples is not None and taken >= request.samples:
                return result
            elapsed = self._io.clock() - started
            self._io.sleep(max(0.0, self._limit("interval_s") - elapsed))

    def _sample(self, request: ModelHostGpuWatchRequest) -> ModelHostGpuWatchResult:
        at = self._io.now().strftime("%Y-%m-%dT%H:%M:%SZ")
        errors: list[str] = []

        # a. Discover NVIDIA display cards from sysfs
        cards_meta = self._discover_cards()

        # b. Run nvidia-smi
        smi_data, smi_errors = self._run_smi(has_cards=bool(cards_meta))
        errors.extend(smi_errors)
        known_path = request.state_dir / "cards.json"
        known = {str(r["pci"]) for r in _records(known_path)}
        cards = self._merge_cards(cards_meta, smi_data, known)
        seen = {card.pci for card in cards}
        if seen - known and not request.dry_run:
            request.state_dir.mkdir(parents=True, exist_ok=True)
            with known_path.open("a", encoding="utf-8") as f:
                f.writelines(
                    json.dumps({"pci": p}) + "\n" for p in sorted(seen - known)
                )

        # c. Record the sample first: the journal look-back of a start can take tens of seconds
        if not request.dry_run:
            self._append_series(request.state_dir, at, request.host, cards, errors)

        # d. Xid events from the kernel journal
        new_xids, journal_ok = self._read_xids(request.state_dir, request.dry_run)
        if not journal_ok:
            errors.append("journalctl failed")

        # e. Alarm logic for Xid 79
        alarm, alarm_failure = self._handle_alarm(
            request, cards_meta, new_xids, journal_ok
        )

        return ModelHostGpuWatchResult(
            at=at,
            host=request.host,
            cards=tuple(cards),
            new_xids=tuple(new_xids),
            alarm=alarm,
            alarm_failure=alarm_failure,
            errors=tuple(errors),
            exit_code=3 if alarm == "indeterminate" or alarm_failure else 0,
        )

    def _discover_cards(self) -> list[dict[str, str | int | None]]:
        """Find all NVIDIA display devices in sysfs."""
        devices_dir = self._io.sys_root / "bus/pci/devices"
        cards: list[dict[str, str | int | None]] = []
        if not devices_dir.exists():
            return cards
        for dev_dir in sorted(devices_dir.iterdir()):
            vendor = _read(dev_dir / "vendor") or ""
            klass = _read(dev_dir / "class") or ""
            if vendor == "0x10de" and klass.startswith("0x03"):
                pci = dev_dir.name
                cards.append(
                    {
                        "pci": pci,
                        "link_speed": _read(dev_dir / "current_link_speed"),
                        "link_width": _int_or_none(
                            _read(dev_dir / "current_link_width")
                        ),
                        "link_max_speed": _read(dev_dir / "max_link_speed"),
                        "link_max_width": _int_or_none(
                            _read(dev_dir / "max_link_width")
                        ),
                    }
                )
        return cards

    def _run_smi(
        self, *, has_cards: bool
    ) -> tuple[dict[str, dict[str, str | None]], list[str]]:
        """Run nvidia-smi and parse output into per-PCI data."""
        errors: list[str] = []
        data: dict[str, dict[str, str | None]] = {}
        try:
            done = self._io.run(
                [
                    "nvidia-smi",
                    f"--query-gpu={_SMI_QUERY}",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=self._limit("smi_timeout_s"),
                check=False,
            )
        except FileNotFoundError:
            if has_cards:
                errors.append("nvidia-smi: not found")
            return data, errors
        except (subprocess.TimeoutExpired, OSError) as exc:
            errors.append(f"nvidia-smi: {exc}")
            return data, errors
        if done.returncode != 0:
            errors.append(f"nvidia-smi rc={done.returncode}")
            return data, errors

        for line in done.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            # Error line: "Unable to determine the device handle for GPU1: 0000:03:00.0: Unknown Error"
            if "Unable to determine" in line:
                # Extract PCI from the line
                match = re.search(
                    r"([0-9A-Fa-f]{4}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}\.[0-9a-fA-F])", line
                )
                if match:
                    pci = _normalise_pci(match.group(1))
                    data[pci] = {"error": line}
                continue
            # Normal CSV line
            cells = [c.strip() for c in line.split(",")]
            if len(cells) < 12:
                continue
            pci_raw = cells[1]
            pci = _normalise_pci(pci_raw)
            data[pci] = {
                "index": cells[0],
                "name": cells[2],
                "temp_c": cells[3],
                "temp_mem_c": cells[4],
                "power_w": cells[5],
                "power_limit_w": cells[6],
                "pstate": cells[7],
                "fan_pct": cells[8],
                "util_pct": cells[9],
                "mem_used_mb": cells[10],
                "event_reasons": cells[11],
            }
        return data, errors

    def _merge_cards(
        self,
        cards_meta: list[dict[str, str | int | None]],
        smi_data: dict[str, dict[str, str | None]],
        known: set[str],
    ) -> list[ModelGpuCardSample]:
        """One sample per card in sysfs, in nvidia-smi or seen before on this host."""
        by_pci = {str(meta["pci"]): meta for meta in cards_meta}
        result: list[ModelGpuCardSample] = []
        for pci in by_pci.keys() | smi_data.keys() | known:
            meta = by_pci.get(pci, {})
            smi = smi_data.get(pci, {})
            error = smi.get("error")
            present = error is None and bool(smi)
            result.append(
                ModelGpuCardSample(
                    pci=pci,
                    present=present,
                    error=error,
                    index=_int_or_none(smi.get("index")),
                    name=smi.get("name"),
                    temp_c=_float_or_none(smi.get("temp_c")),
                    temp_mem_c=_float_or_none(smi.get("temp_mem_c")),
                    power_w=_float_or_none(smi.get("power_w")),
                    power_limit_w=_float_or_none(smi.get("power_limit_w")),
                    pstate=smi.get("pstate"),
                    fan_pct=_float_or_none(smi.get("fan_pct")),
                    util_pct=_float_or_none(smi.get("util_pct")),
                    mem_used_mb=_float_or_none(smi.get("mem_used_mb")),
                    event_reasons=smi.get("event_reasons"),
                    link_speed=str(meta["link_speed"])
                    if meta.get("link_speed")
                    else None,
                    link_width=_int_or_none(str(meta.get("link_width"))),
                    link_max_speed=str(meta["link_max_speed"])
                    if meta.get("link_max_speed")
                    else None,
                    link_max_width=_int_or_none(str(meta.get("link_max_width"))),
                )
            )
        result.sort(key=lambda c: c.pci)
        return result

    def _read_xids(
        self, state_dir: Path, dry_run: bool = False
    ) -> tuple[list[ModelGpuXidEvent], bool]:
        """Read Xid events from journal, deduplicate against known state."""
        # Determine epoch: first call looks back, later calls use previous read time - 60
        read_now = int(self._io.now().timestamp())
        if self._journal_epoch is None:
            epoch = read_now - int(self._limit("backfill_hours")) * 3600
        else:
            epoch = self._journal_epoch - 60

        # Load known events
        xid_path = state_dir / "xid.jsonl"
        known = {
            (r.get("boot_id"), r.get("monotonic_us"), r.get("message"))
            for r in _records(xid_path)
        }

        # Run journalctl
        try:
            done = self._io.run(
                [
                    "journalctl",
                    "_TRANSPORT=kernel",
                    f"--since=@{epoch}",
                    "--grep=NVRM: Xid",
                    "-q",
                    "-o",
                    "json",
                    "--no-pager",
                ],
                capture_output=True,
                text=True,
                timeout=self._limit("journal_timeout_s"),
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError, FileNotFoundError):
            return [], False

        # --grep exits 1 with nothing on either stream when no line matches.
        no_match = done.returncode == 1 and not (done.stdout or done.stderr).strip()
        if done.returncode != 0 and not no_match:
            return [], False

        self._journal_epoch = read_now
        new_xids: list[ModelGpuXidEvent] = []

        for line in done.stdout.splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            message = obj.get("MESSAGE")
            if not isinstance(message, str):
                continue
            boot_id = obj.get("_BOOT_ID", "")
            mono_str = obj.get("__MONOTONIC_TIMESTAMP", "0")
            realtime_str = obj.get("__REALTIME_TIMESTAMP", "0")
            try:
                mono = int(mono_str)
            except ValueError:
                mono = 0
            try:
                realtime = int(realtime_str)
            except ValueError:
                realtime = 0

            m = _XID_RE.search(message)
            if not m:
                continue
            pci_raw = m.group(1)
            code = int(m.group(2))
            # Normalise PCI: add .0 if no function part
            if "." not in pci_raw.split(":")[-1]:
                pci_raw = pci_raw + ".0"
            pci = _normalise_pci(pci_raw)

            # Convert realtime microseconds to ISO time
            at = datetime.fromtimestamp(realtime / 1_000_000, tz=UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )

            event = ModelGpuXidEvent(
                boot_id=boot_id,
                monotonic_us=mono,
                at=at,
                pci=pci,
                code=code,
                message=message,
            )
            key = (boot_id, mono, message)
            if key not in known:
                known.add(key)
                new_xids.append(event)

        # Append new events to xid.jsonl (not on dry_run)
        if dry_run:
            return new_xids, True
        if new_xids and not state_dir.exists():
            state_dir.mkdir(parents=True, exist_ok=True)
        if new_xids:
            torn = xid_path.exists() and not xid_path.read_bytes().endswith(b"\n")
            with xid_path.open("a", encoding="utf-8") as f:
                if torn:
                    f.write("\n")
                for event in new_xids:
                    f.write(json.dumps(asdict(event), separators=(",", ":")) + "\n")
                f.flush()
                os.fsync(f.fileno())

        return new_xids, True

    def _append_series(
        self,
        state_dir: Path,
        at: str,
        host: str,
        cards: list[ModelGpuCardSample],
        errors: list[str],
    ) -> None:
        """Append one JSON line to gpu.jsonl, rotating if needed."""
        state_dir.mkdir(parents=True, exist_ok=True)
        series_path = state_dir / "gpu.jsonl"

        # Rotate if needed
        if series_path.exists() and series_path.stat().st_size >= self._limit(
            "series_max_bytes"
        ):
            # Shift existing rotated files
            for i in range(int(self._limit("series_files")) - 1, 0, -1):
                src = state_dir / f"gpu.jsonl.{i}"
                dst = (
                    state_dir / f"gpu.jsonl.{i + 1}"
                    if i + 1 < int(self._limit("series_files"))
                    else None
                )
                if src.exists():
                    if dst:
                        src.rename(dst)
                    else:
                        src.unlink()
            series_path.rename(state_dir / "gpu.jsonl.1")

        row = {
            "at": at,
            "host": host,
            "cards": [asdict(c) for c in cards],
            "errors": errors,
        }
        with series_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def _handle_alarm(
        self,
        request: ModelHostGpuWatchRequest,
        cards_meta: list[dict[str, str | int | None]],
        new_xids: list[ModelGpuXidEvent],
        journal_ok: bool,
    ) -> tuple[str, str]:
        """Handle Xid 79 alarm logic. Returns (alarm_state, first_failure)."""
        if not journal_ok:
            return "indeterminate", ""

        # Read current boot id
        boot_id_raw = _read(self._io.proc_root / "sys/kernel/random/boot_id") or ""
        current_boot = boot_id_raw.replace("-", "")

        # Load all known Xid events
        all_xids = [
            ModelGpuXidEvent(
                boot_id=str(r["boot_id"]),
                monotonic_us=int(str(r["monotonic_us"])),
                at=str(r["at"]),
                pci=str(r["pci"]),
                code=int(str(r["code"])),
                message=str(r["message"]),
            )
            for r in _records(request.state_dir / "xid.jsonl")
        ]

        # Determine current alarm subjects:
        # Xid 79 events whose boot_id == current boot, plus any NEW Xid 79 of this call
        current_subjects: dict[str, ModelGpuXidEvent] = {}
        for event in all_xids:
            if event.code == 79 and event.boot_id == current_boot:
                subject = f"{request.host}:{event.pci}"
                current_subjects[subject] = event
        for event in new_xids:
            if event.code == 79:
                subject = f"{request.host}:{event.pci}"
                current_subjects[subject] = event

        alarm_state = "alarm" if current_subjects else "ok"

        if request.dry_run:
            return alarm_state, ""

        # Load persisted alarm state
        alarm_path = request.state_dir / "alarm.json"
        alarm_state_data: dict[str, dict[str, object]] = {}
        if alarm_path.exists():
            try:
                alarm_state_data = json.loads(alarm_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                alarm_state_data = {}

        # An alarm whose raise has not got out stays pending after its subject stops being current
        pending = {
            subject: entry
            for subject, entry in alarm_state_data.items()
            if subject not in current_subjects and not entry.get("delivered", False)
        }
        if pending:
            alarm_state = "alarm"
        details = {
            subject: f"Xid 79 on {request.host} pci={event.pci} at={event.at}"
            for subject, event in current_subjects.items()
        }
        for subject, entry in pending.items():
            details[subject] = str(entry.get("detail") or f"Xid 79 on {subject}")

        now_ts = self._io.now().timestamp()
        first_failure = ""
        new_alarm_data: dict[str, dict[str, object]] = {}

        # Raise alarms for current and pending subjects
        for subject, detail in details.items():
            existing = alarm_state_data.get(subject)
            should_raise = False
            if existing is None:
                should_raise = True
            elif not existing.get("delivered", False):
                attempted_at = existing.get("attempted_at", "")
                if isinstance(attempted_at, str) and attempted_at:
                    try:
                        attempted_dt = datetime.fromisoformat(attempted_at)
                        if (now_ts - attempted_dt.timestamp()) >= self._limit(
                            "alarm_retry_s"
                        ):
                            should_raise = True
                    except ValueError:
                        should_raise = True
                else:
                    should_raise = True

            if should_raise and self._io.alarm:
                failure = self._io.alarm.raised(subject, detail)
                if failure and not first_failure:
                    first_failure = failure
                new_alarm_data[subject] = {
                    "delivered": failure == "",
                    "attempted_at": self._io.now().isoformat(),
                    "detail": detail,
                }
            elif existing:
                new_alarm_data[subject] = existing

        # Clear delivered alarms for subjects no longer current; a pending one waits for a later sample
        for subject in list(alarm_state_data.keys()):
            if subject not in details and self._io.alarm:
                detail = f"Xid 79 cleared for {subject}"
                failure = self._io.alarm.cleared(subject, detail)
                if failure and not first_failure:
                    first_failure = failure
                if failure != "":
                    # Keep in state if clear failed
                    new_alarm_data[subject] = alarm_state_data[subject]
                # If failure == "", drop from state (don't add to new_alarm_data)

        # Persist alarm state atomically
        request.state_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = request.state_dir / f"alarm.json.{os.getpid()}.tmp"
        tmp_path.write_text(
            json.dumps(new_alarm_data, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(tmp_path, alarm_path)

        return alarm_state, first_failure


def _line(result: ModelHostGpuWatchResult) -> dict[str, object]:
    return {
        "status": "degraded" if result.errors else "ok",
        "at": result.at,
        "cards": len(result.cards),
        "lost": [card.pci for card in result.cards if not card.present],
        "alarm": result.alarm,
        "alarm_failure": result.alarm_failure,
        "errors": list(result.errors),
    }


def request_from_argv(argv: list[str]) -> ModelHostGpuWatchRequest:
    """The request of the unit's command line: ``--state-dir <dir>``, ``--host``, ``--once``, ``--dry-run``, ``--probe``."""
    values = dict(pairwise(argv))
    return ModelHostGpuWatchRequest(
        host=values.get("--host") or socket.gethostname(),
        state_dir=Path(values.get("--state-dir", ".")),
        dry_run="--dry-run" in argv,
        probe="--probe" in argv or "--state-dir" not in values,
        samples=1 if "--once" in argv else None,
    )


def run_unit(argv: list[str] | None = None) -> int:
    """Run the watcher for one command line over the host's own ports; the exit code is the last sample's."""
    handler = HandlerHostGpuWatch(ModelONEXContainer())
    request = request_from_argv(sys.argv[1:] if argv is None else argv)
    return handler.handle(request).exit_code
