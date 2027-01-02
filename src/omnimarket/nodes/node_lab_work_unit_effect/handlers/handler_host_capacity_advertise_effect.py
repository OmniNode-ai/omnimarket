# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerHostCapacityAdvertiseEffect -- this pool host's capacity, as an
advertisement (OMN-20105).

Canonical def-B handler: ``handle(request: ModelHostCapacityProbeRequest) ->
ModelHostCapacityAdvertisement``. It is the only reader of load, cores and
memory in the lab work path; placement reads the published advertisements.

``advertised_at`` is stamped here from the handler's clock, never taken from
the caller (the request has no such field). An unreadable reading raises
:class:`HostCapacityUnreadableError` and produces no advertisement: a reader
downstream sees the host's advertisements go stale, which placement treats as
``could_not_check``, never as an idle host.

:class:`HostAdvertiser` (OMN-21811) publishes those advertisements for the serve
process and judges whether the host has gone silent. On 2026-10-31 the CI bus
broker was down from about 10:05Z to 13:26Z; on every pool host one failed
publish ended the advertiser task with its exception never read, the process
and its command consumer stayed up, and the pool read no host for the rest of
the day. A failed publish is now logged and the next beat retries; a host that
has published nothing for the contract's ``capacity.silent_exit_seconds`` is
reported silent, and ``serve`` leaves non-zero so its supervisor restarts it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.errors import RuntimeHostError

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus, event_type_for
from omnimarket.handlers.admit_bars_overlay import AdmitLimitsUnreadError
from omnimarket.handlers.host_capacity_overlay import load_host_capacity_limits
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.lane_toolchain import load_lane_toolchain_table
from omnimarket.models.model_environment_layout import ModelEnvironmentLayout
from omnimarket.models.model_host_capacity import (
    ModelHostCapacityBars,
    ModelHostCapacityReading,
    ModelHostCapacityRequest,
)
from omnimarket.models.model_host_capacity_advertisement import (
    DISK_FREE_TOOL_PREFIX,
)
from omnimarket.nodes.node_host_capacity_compute.handlers.handler_host_capacity import (
    HandlerHostCapacity,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelHostCapacityAdvertisement,
    ModelHostCapacityProbeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    DISK_WATERMARK_PAGE_TOOL,
    DISK_WATERMARK_VOLUME_TOOL_PREFIX,
    RUN_ROOT_WRITABLE_TOOL_PREFIX,
    HostReading,
    LocalHostReader,
    ProtocolHostReader,
    default_registry_root,
    default_run_root,
    read_clone_tools,
    read_environment_tools,
    read_run_root_writable,
    tools_for_drain_and_lanes,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_shell_work_runner import (
    _env as unit_environment,
)

#: Advertised beside ``disk-watermark:page`` when no volume past its mark holds a folder a unit writes (OMN-28167); the
#: value names the needs and kinds that stay refused. Placement reads this prefix. It stays short: a longer
#: ``disk-watermark-`` name matches the public boundary check's key pattern.
_SPARE_TOOL_PREFIX = "disk-watermark-spare:"


def _watermark_tools(host_name: str) -> tuple[str, ...]:
    """The disk watermark pseudo-tools of this host's reading file: none below the page mark (or with no watermark deployed,
    OMN-23390), else the page flag and one line per volume past its mark (OMN-28162)."""
    from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
        read_level,
        read_paged_volumes,
    )

    if read_level(host_name) != "page":
        return ()
    return (
        DISK_WATERMARK_PAGE_TOOL,
        *(
            f"{DISK_WATERMARK_VOLUME_TOOL_PREFIX}{line}"
            for line in read_paged_volumes(host_name)
        ),
    )


def _served_work_root() -> Path | None:
    """The ``--work-root`` this process was started with, the one its units run under; None for a process with none.
    Read from the command line so any thread sees it; the installed serve unit always passes it."""
    words = sys.argv
    for index, word in enumerate(words):
        name, joined, value = word.partition("=")
        if name == "--work-root":
            value = value if joined else "".join(words[index + 1 : index + 2])
            return Path(value) if value else None
    return None


def _device_of(path: Path) -> int | None:
    """The device ``path`` sits on, or that of its nearest existing parent; None when it cannot be read."""
    for probe in (path, *path.parents):
        try:
            return os.stat(probe).st_dev
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return None


def _spare_tool(
    work_root: Path,
    mark: tuple[str, ...],
    environ: Mapping[str, str],
    device_of: Callable[[Path], int | None],
) -> str | None:
    """The spare pseudo-tool when each volume line of ``mark`` names a mount that was read and holds no folder of the
    node contract's ``disk_mark``; None refuses the whole host."""
    # Each line begins with its mount: "<mount> has <n> GiB free, ..." (read_paged_volumes, OMN-28162).
    lines = [
        tool.removeprefix(DISK_WATERMARK_VOLUME_TOOL_PREFIX).partition(" has ")
        for tool in mark
        if tool.startswith(DISK_WATERMARK_VOLUME_TOOL_PREFIX)
    ]
    home = environ.get("HOME")
    if not home or not lines:
        return None
    if not all(found and mount.startswith("/") for mount, found, _ in lines):
        return None
    rule = yaml.safe_load(CONTRACT_PATH.read_text())["disk_mark"]
    folders = (
        work_root,
        *(work_root / name for name in rule["unit_work_folders"]),
        *(Path(home) / name for name in rule["unit_home_folders"]),
        *(Path(name) for name in rule["unit_fixed_folders"]),
        *(
            Path(v)
            for name in rule["unit_folder_variables"]
            if (v := environ.get(name))
        ),
    )
    marked = {device_of(Path(mount)) for mount, _, _ in lines}
    written = {device_of(folder) for folder in folders}
    if None in marked | written or marked & written:
        return None
    return _SPARE_TOOL_PREFIX + ",".join(rule["spare_excludes"])


class HandlerHostCapacityAdvertiseEffect:
    """EFFECT handler: read this host and return its advertisement."""

    #: Where the drives are read from; a host with no such file reads ``/`` alone.
    mounts_file = Path("/proc/mounts")

    def __init__(
        self,
        reader: ProtocolHostReader | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        limits: Callable[[], ModelHostCapacityBars] = load_host_capacity_limits,
        watermark: Callable[[str], tuple[str, ...]] = _watermark_tools,
        run_root: Callable[[], Path] = default_run_root,
        registry_root: Callable[[], Path | None] = default_registry_root,
        work_root: Callable[[], Path | None] = _served_work_root,
        device_of: Callable[[Path], int | None] = _device_of,
        drives: Callable[[], list[str]] | None = None,
    ) -> None:
        self._reader = reader or LocalHostReader()
        self._now = now
        self._limits = limits
        self._watermark = watermark
        self._run_root = run_root
        self._registry_root = registry_root
        # Where this process's units run (OMN-28167); a process that runs none never says a marked volume is clear of them.
        self._work_root = work_root
        self._device_of = device_of
        # The host's drive reading (OMN-28970); two producers given one reading advertise the same bytes.
        self._drives = drives or self._disk_free_tools

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    def handle(
        self, request: ModelHostCapacityProbeRequest
    ) -> ModelHostCapacityAdvertisement:
        # The declared advertised tools (node and pnpm) are always probed, whatever the host overlay's probe list names (OMN-20266).
        declared = load_lane_toolchain_table().advertised
        reading = self._reader.read(sorted({*request.tools, *declared}))
        tools = set(reading.tools)
        tools.update(self._drives())
        mark = self._watermark(request.host_name)
        tools.update(mark)
        if mark and (root := self._work_root()) is not None:
            spare = _spare_tool(root, mark, unit_environment(), self._device_of)
            if spare:
                tools.add(spare)
        writable = read_run_root_writable(self._run_root())
        if writable is not None:
            tools.add(f"{RUN_ROOT_WRITABLE_TOOL_PREFIX}{str(writable).lower()}")
        registry_root = self._registry_root()
        tools.update(read_clone_tools(registry_root))
        tools.update(read_environment_tools(registry_root, environment_layout()))
        tools.update(
            tools_for_drain_and_lanes(request.draining_until, request.running_lanes)
        )
        max_units, record, refusal = self._slot_cap(request, reading)
        return ModelHostCapacityAdvertisement(
            host_name=request.host_name,
            cores=reading.cores,
            load1=reading.load1,
            mem_available_bytes=reading.mem_available_bytes,
            tools=sorted(tools),
            running_units=request.running_units,
            max_units=max_units,
            rank_penalty=request.rank_penalty,
            advertised_at=self._now(),
            cadence_seconds=request.cadence_seconds,
            mem_total_bytes=reading.mem_total_bytes,
            swap_in_kb_s=reading.swap_in_kb_s,
            swap_out_kb_s=reading.swap_out_kb_s,
            cpu_psi_avg60=reading.cpu_psi_avg60,
            io_psi_avg60=reading.io_psi_avg60,
            slot_cap_record=record,
            capacity_refusal=refusal,
        )

    def _disk_free_tools(self) -> list[str]:
        """One ``disk-free:`` pseudo-tool per drive (OMN-28970); a drive that cannot be read gives none, never zero.

        A drive is a writable block device, once, at its shortest mount; ``/`` is always one. Image filesystems,
        read-only mounts and boot partitions take no unit's files and are left out.
        """
        try:
            text = self.mounts_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            text = ""
        by_device: dict[str, str] = {}
        for line in text.splitlines():
            fields = line.split()
            if len(fields) < 4 or not fields[0].startswith("/dev/"):
                continue
            # A space in a mounted path is written as a three-digit octal escape.
            mount = re.sub(
                r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[1]
            )
            if (
                fields[2] in ("squashfs", "iso9660", "udf")
                or "ro" in fields[3].split(",")
                or mount == "/boot"
                or mount.startswith("/boot/")
            ):
                continue
            if fields[0] not in by_device or len(mount) < len(by_device[fields[0]]):
                by_device[fields[0]] = mount
        tools: list[str] = []
        for mount in sorted({"/", *by_device.values()}):
            try:
                stat = os.statvfs(mount)
            except OSError:
                continue
            tools.append(
                f"{DISK_FREE_TOOL_PREFIX}{stat.f_bavail * stat.f_frsize}:{mount}"
            )
        return tools

    def _slot_cap(
        self, request: ModelHostCapacityProbeRequest, reading: HostReading
    ) -> tuple[int, str, str]:
        """The advertised slot cap, the line recording its inputs, and the refusal ('' when the host is admitted).

        The cap is the capacity node's, held under the serve process's worker pool (``request.max_units``, the
        most units it can run). A reading with no total memory, or no overlay to read the limits from, advertises
        the worker pool as before and says so in the record instead of a computed cap.
        """
        if reading.mem_total_bytes is None:
            return (
                request.max_units,
                f"fixed max_units={request.max_units}: total memory unread",
                "",
            )
        try:
            limits = self._limits()
        except AdmitLimitsUnreadError as exc:  # no unit is placed on an unjudged host
            logger.warning("shared admission limits unread: %s", exc)
            return (
                request.max_units,
                f"fixed max_units={request.max_units}: shared admission limits unread",
                str(exc),
            )
        except (
            NodeOverlayError
        ) as exc:  # the advertisement says the cap was not computed
            logger.warning("host_capacity overlay unavailable: %s", exc)
            return (
                request.max_units,
                f"fixed max_units={request.max_units}: host_capacity overlay unavailable",
                "",
            )
        verdict = HandlerHostCapacity().handle(
            ModelHostCapacityRequest(
                reading=ModelHostCapacityReading(
                    host=request.host_name,
                    logical_cores=reading.cores,
                    mem_total_gb=reading.mem_total_bytes / 1024**3,
                    mem_avail_gb=reading.mem_available_bytes / 1024**3,
                    swap_in_kb_s=reading.swap_in_kb_s,
                    swap_out_kb_s=reading.swap_out_kb_s,
                    load_one_minute=reading.load1,
                    running_lanes=request.running_units,
                    cpu_psi_avg60=reading.cpu_psi_avg60,
                    io_psi_avg60=reading.io_psi_avg60,
                ),
                limits=limits,
            )
        )
        cap = max(1, min(request.max_units, verdict.slot_cap))
        return (
            cap,
            f"{verdict.record()} psi_bar_cpu/io={limits.max_cpu_psi:g}/{limits.max_io_psi:g} "
            f"workers={request.max_units}",
            "; ".join(verdict.refusals),
        )


logger = logging.getLogger(__name__)

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"


def environment_layout() -> ModelEnvironmentLayout:
    """The node contract's ``capacity.test_environment``."""
    declared = yaml.safe_load(CONTRACT_PATH.read_text())["capacity"]["test_environment"]
    return ModelEnvironmentLayout.model_validate(declared)


def silent_exit_seconds() -> int:
    """How long a host may publish nothing before it is silent: the node contract's ``capacity.silent_exit_seconds``."""
    return int(
        yaml.safe_load(CONTRACT_PATH.read_text())["capacity"]["silent_exit_seconds"]
    )


class HostAdvertiser:
    """Publishes one host's capacity advertisements and says when the host has published none for too long."""

    def __init__(
        self,
        host: str,
        clock: Callable[[], float] = time.monotonic,
        silent_seconds: int | None = None,
    ) -> None:
        self._host = host
        self._clock = clock
        self._silent_seconds = silent_seconds or silent_exit_seconds()
        self.failures = 0
        self.last_published = clock()
        self.armed = False
        self.reported = False

    def arm(self) -> None:
        """Start judging: a host started without an advertiser is never silent."""
        self.armed = True
        self.last_published = self._clock()

    async def publish(
        self,
        bus: ProtocolLabRunBus,
        topic: str,
        ad: ModelHostCapacityAdvertisement,
    ) -> bool:
        """Publish ``ad``; a failed publish is logged and answers False so the next beat retries."""
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=ad.model_dump(mode="json"),
            correlation_id=uuid.uuid4(),
            event_type=event_type_for(topic),
        )
        body = json.dumps(envelope.model_dump(mode="json")).encode("utf-8")
        try:
            await bus.publish(topic, self._host.encode("utf-8"), body)
        except (RuntimeHostError, OSError, TimeoutError):
            self.failures += 1
            logger.exception(
                "lab-work host %s: capacity publish failed (%d so far), the next beat retries",
                self._host,
                self.failures,
            )
            return False
        self.last_published = self._clock()
        self.reported = False
        return True

    def silent(self) -> bool:
        """True once the advertiser is armed and has published nothing for the bound; logged once per silence.

        Its clock is its own (monotonic), never the host's injected unit clock, so a test that jumps the unit clock
        to age a held unit does not age the advertiser with it.
        """
        gap = self._clock() - self.last_published
        if not self.armed or gap <= self._silent_seconds:
            return False
        if not self.reported:
            self.reported = True
            logger.critical(
                "lab-work host %s: no capacity advertisement published for %ds (bound %ds, %d failed publishes); "
                "serve leaves non-zero so its supervisor restarts it",
                self._host,
                int(gap),
                self._silent_seconds,
                self.failures,
            )
        return True


__all__ = [
    "HandlerHostCapacityAdvertiseEffect",
    "HostAdvertiser",
    "silent_exit_seconds",
]
