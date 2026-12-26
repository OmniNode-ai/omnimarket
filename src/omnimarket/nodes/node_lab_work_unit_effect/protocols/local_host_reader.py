# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads this host's cores, load1, available memory and tools (OMN-20105).

The one place the lab work unit node reads the machine. Linux: ``/proc/meminfo``
``MemAvailable``. macOS: ``vm_stat`` free plus inactive plus speculative pages,
the reading ``onex-lab-run`` already uses. Load comes from ``os.getloadavg`` on
both. Any unreadable value raises :class:`HostCapacityUnreadableError`; the
reader never returns a zero-filled reading, because a zero would advertise an
idle host.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from omnimarket.models.model_environment_layout import ModelEnvironmentLayout

_EXTRA_PATH = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")
#: A pseudo-tool: present only when ``claude auth status`` reports ``loggedIn: true``. A binary on
#: the PATH is not a login (a Mac's keychain is locked over ssh and the same binary reports logged
#: out), so a headless Claude unit asks for this, never for ``claude``.
CLAUDE_LOGIN_TOOL = "claude-login"
#: A pseudo-tool (OMN-20266): present only when ``gh auth status`` exits 0. ``gh`` on the PATH is not a login (a locked
#: keychain over ssh leaves a host with a binary and no token), so a unit that pushes or opens a PR asks for this.
GH_LOGIN_TOOL = "gh-login"
_GH_BINARY = "gh"
_LOGIN_TTL_SECONDS = 300.0
#: A pseudo-tool ``lane-guard:<sha256>`` for each lane guard installed on this host whose bytes still hash to
#: the sha256 in its directory name (``install_lane_guard.py install-guard`` writes
#: ``~/.local/share/onex-lane-guard/sha256/<sha256>/lane_guard_host.py``). A bus unit runs a stub that execs
#: that exact copy and exits 78 LANE-GUARD-MISSING when it is absent or altered, so placement reads this to
#: refuse a host that would fail the unit in seconds (OMN-17427: h203 had none and failed at least seven
#: units in 0 s while staying the freest host). It rides ``tools`` and not a new field, so a caller on an older
#: omnimarket still parses the advertisement instead of dropping the host.
LANE_GUARD_TOOL_PREFIX = "lane-guard:"
#: A pseudo-tool ``cpu-temp-c:<degrees>`` carrying the CPU package temperature (k10temp Tctl, or coretemp Package id)
#: of a Linux host with such a sensor, one decimal. It rides ``tools`` for the same reason the lane guard does: a
#: caller on an older omnimarket still parses the advertisement. A host with no sensor (a Mac, a VM) advertises none
#: and is never judged on temperature. Pool placement reads it against the host row's ``max_cpu_c`` bar.
CPU_TEMP_TOOL_PREFIX = "cpu-temp-c:"
#: The pseudo-tool carrying the I/O ``full`` avg60 percent: the share of time every task waited on a disk.
IO_FULL_PSI_TOOL_PREFIX = "io-full-psi:"
#: A pseudo-tool ``disk-watermark:page`` that a host advertises while its watermark reading file reads ``page`` (OMN-23390):
#: a volume is past its high-water mark, which sits above the admission floor, so pool placement refuses new units there
#: before the floor does. A host below the page mark advertises none. It rides ``tools`` for the same reason the lane guard does.
DISK_WATERMARK_PAGE_TOOL = "disk-watermark:page"
#: One pseudo-tool ``disk-watermark-volume:<text>`` per volume past its page mark, beside the one above (OMN-28162): the text names
#: the mount, its free space, the space needed and the setting that holds the mark, so a refusal says all four. An older host
#: advertises none, and its refusal then says only that a volume is past its mark.
DISK_WATERMARK_VOLUME_TOOL_PREFIX = "disk-watermark-volume:"
#: A pseudo-tool ``run-root-writable:true|false`` carrying whether this host's lab-run runs directory accepts a new run (OMN-23384).
#: A read-only directory fails every lane's prepare step on the host (exit 70) while the host reads idle, so placement skips a host
#: reading ``false``. A host whose directory does not exist yet advertises none (unread, never ``false``). It rides ``tools`` for the same
#: reason the lane guard does.
RUN_ROOT_WRITABLE_TOOL_PREFIX = "run-root-writable:"
#: Pseudo-tools ``clone-root:read`` and ``clone-writable:<repo>:true|false`` (OMN-20266): the host read its registry root and found, per
#: git clone under it, whether the clone accepts a new entry for this user. Placement refuses a unit whose repo has no writable clone
#: on a host that read its root; a host that advertises no marker (unread) stays placeable. They ride ``tools`` for the same reason the lane guard does.
CLONE_ROOT_READ_TOOL = "clone-root:read"
CLONE_WRITABLE_TOOL_PREFIX = "clone-writable:"
#: Pseudo-tools ``test-env:<repo>:current`` and ``test-env:<repo>:stale`` (OMN-28225): a clone under the registry root that carries
#: the contract's test requirements file has an environment, current when its interpreter runs and its stamp holds that file's sha256,
#: else stale. A repo with no such clone advertises neither (unread). They ride ``tools`` for the same reason the lane guard does.
TEST_ENVIRONMENT_TOOL_PREFIX = "test-env:"
#: A pseudo-tool ``draining-until:<UTC ISO-8601 with trailing Z, seconds precision>`` carrying the moment a host's drain mark expires (OMN-24489).
#: Present only while a mark is in force; a host with no mark advertises none. It rides ``tools`` for the same reason the lane guard does: a caller on an older
#: omnimarket still parses the advertisement instead of dropping the host.
DRAINING_UNTIL_TOOL_PREFIX = "draining-until:"
#: One pseudo-tool ``lane-running:<lane name>`` per lane running on the host (OMN-24489). The lanes ride ``tools`` for the same reason the lane guard does.
LANE_RUNNING_TOOL_PREFIX = "lane-running:"
#: The single pseudo-tool ``lanes-read:ok`` a host advertises only when its lane read succeeded (OMN-24489). Its absence means the lanes were NOT read
#: (never a measured zero), so a caller on an older omnimarket still parses the advertisement instead of dropping the host.
LANES_READ_TOOL = "lanes-read:ok"
_HWMON_ROOT = Path("/sys/class/hwmon")
_CPU_CHIPS = ("k10temp", "coretemp")
_CPU_LABELS = ("Tctl", "Package id")
_GUARD_DIR = Path(".local") / "share" / "onex-lane-guard" / "sha256"
_GUARD_FILE = "lane_guard_host.py"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def io_full_psi_tools(root: Path = Path("/proc/pressure")) -> tuple[str, ...]:
    """The ``io-full-psi:`` pseudo-tool of this host's I/O ``full`` avg60; nothing where it is unread.

    A pseudo-tool, not an advertisement field: the advertisement refuses an unknown field, so a reader on an
    earlier revision would drop the whole host.
    """
    value = read_psi_avg60("io", root, line="full")
    return () if value is None else (f"{IO_FULL_PSI_TOOL_PREFIX}{value:.2f}",)


def io_full_psi_from_tools(tools: Iterable[str]) -> float | None:
    """The I/O ``full`` avg60 an advertisement's ``io-full-psi:`` pseudo-tool carries, or None when it carries none."""
    for tool in tools:
        if tool.startswith(IO_FULL_PSI_TOOL_PREFIX):
            try:
                return float(tool[len(IO_FULL_PSI_TOOL_PREFIX) :])
            except ValueError:
                return None
    return None


def cpu_temp_from_tools(tools: Iterable[str]) -> float | None:
    """The CPU temperature an advertisement's ``cpu-temp-c:`` pseudo-tool carries, or None when it carries none."""
    for tool in tools:
        if tool.startswith(CPU_TEMP_TOOL_PREFIX):
            try:
                return float(tool[len(CPU_TEMP_TOOL_PREFIX) :])
            except ValueError:
                return None
    return None


def run_root_writable_from_tools(tools: Iterable[str]) -> bool | None:
    """Whether an advertisement's ``run-root-writable:`` pseudo-tool reads true or false; None when it carries none (unread)."""
    for tool in tools:
        if tool.startswith(RUN_ROOT_WRITABLE_TOOL_PREFIX):
            value = tool[len(RUN_ROOT_WRITABLE_TOOL_PREFIX) :]
            if value in ("true", "false"):
                return value == "true"
    return None


def read_run_root_writable(run_root: Path) -> bool | None:
    """Whether ``run_root`` accepts a new entry for this user; None when the directory does not exist (unread)."""
    if not run_root.is_dir():
        return None
    return os.access(run_root, os.W_OK | os.X_OK)


def clone_writable_from_tools(tools: Iterable[str], repo: str) -> bool | None:
    """Whether the host holds a writable clone of ``repo`` (name without owner); None when it did not read its registry root."""
    names = list(tools)
    if CLONE_ROOT_READ_TOOL not in names:
        return None
    return f"{CLONE_WRITABLE_TOOL_PREFIX}{repo}:true" in names


def read_clone_tools(registry_root: Path | None) -> list[str]:
    """The clone pseudo-tools of ``registry_root``: empty when the directory does not exist (unread), else the marker plus one
    ``clone-writable:<repo>:true|false`` per git clone directly under it."""
    if registry_root is None or not registry_root.is_dir():
        return []
    tools = [CLONE_ROOT_READ_TOOL]
    for entry in sorted(registry_root.iterdir()):
        if entry.is_dir() and (entry / ".git").exists():
            writable = os.access(entry, os.W_OK | os.X_OK)
            tools.append(
                f"{CLONE_WRITABLE_TOOL_PREFIX}{entry.name}:{str(writable).lower()}"
            )
    return tools


def environment_reading_from_tools(tools: Iterable[str], repo: str) -> bool | None:
    """True when ``repo``'s test environment reads current on the host, False when stale, None when the host did not read it."""
    names = set(tools)
    if f"{TEST_ENVIRONMENT_TOOL_PREFIX}{repo}:stale" in names:
        return False
    return True if f"{TEST_ENVIRONMENT_TOOL_PREFIX}{repo}:current" in names else None


def read_environment_tools(
    registry_root: Path | None, layout: ModelEnvironmentLayout
) -> list[str]:
    """One pseudo-tool per clone under ``registry_root`` that carries the requirements file; a clone that cannot be read gives none."""
    if registry_root is None or not registry_root.is_dir():
        return []
    tools: list[str] = []
    for entry in sorted(registry_root.iterdir()):
        try:
            requirements = entry / layout.requirements
            if not (entry / ".git").exists() or not requirements.is_file():
                continue
            stamp = entry / layout.stamp
            current = (
                os.access(entry / layout.interpreter, os.X_OK)
                and stamp.is_file()
                and stamp.read_text(encoding="utf-8").strip()
                == hashlib.sha256(requirements.read_bytes()).hexdigest()
            )
        except (OSError, UnicodeError):
            continue
        state = "current" if current else "stale"
        tools.append(f"{TEST_ENVIRONMENT_TOOL_PREFIX}{entry.name}:{state}")
    return tools


def default_registry_root() -> Path | None:
    """The registry root of this host: ``$OMNI_HOME``; None (unread) when the host sets none."""
    configured = os.environ.get("OMNI_HOME")
    return Path(configured) if configured else None


def default_run_root() -> Path:
    """The lab-run runs directory of this host: ``~/lab-run/runs``, the directory every lane's prepare step writes into."""
    return Path.home() / "lab-run" / "runs"


def disk_watermark_paged(tools: Iterable[str]) -> bool:
    """Whether an advertisement carries the ``disk-watermark:page`` pseudo-tool."""
    return DISK_WATERMARK_PAGE_TOOL in tools


def disk_watermark_reason(tools: Iterable[str]) -> str:
    """The refusal of a host that advertises ``disk-watermark:page``: each volume past its mark, or the bare fact from an older host."""
    volumes = [
        tool[len(DISK_WATERMARK_VOLUME_TOOL_PREFIX) :]
        for tool in tools
        if tool.startswith(DISK_WATERMARK_VOLUME_TOOL_PREFIX)
    ]
    return "disk watermark: " + (
        "; ".join(volumes)
        or "a volume is past its page mark, so this host takes no new unit before the admission floor"
    )


def draining_until_from_tools(tools: Iterable[str]) -> datetime | None:
    """The drain mark an advertisement's ``draining-until:`` pseudo-tool carries, or None when it carries none or the value is unparsable."""
    for tool in tools:
        if tool.startswith(DRAINING_UNTIL_TOOL_PREFIX):
            try:
                stamp = datetime.fromisoformat(
                    tool[len(DRAINING_UNTIL_TOOL_PREFIX) :].replace("Z", "+00:00")
                )
            except ValueError:
                return None
            return (
                stamp.replace(tzinfo=UTC)
                if stamp.tzinfo is None
                else stamp.astimezone(UTC)
            )
    return None


def running_lanes_from_tools(tools: Iterable[str]) -> tuple[str, ...] | None:
    """The lanes an advertisement's ``lane-running:`` pseudo-tools carry, or None when it carries no ``lanes-read:ok`` (the lanes were not read)."""
    if LANES_READ_TOOL not in tools:
        return None
    return tuple(
        sorted(
            tool[len(LANE_RUNNING_TOOL_PREFIX) :]
            for tool in tools
            if tool.startswith(LANE_RUNNING_TOOL_PREFIX)
        )
    )


def tools_for_drain_and_lanes(
    draining_until: datetime | None, lanes: Sequence[str] | None
) -> list[str]:
    """The pseudo-tools to add for a drain mark and the lanes a host is running (OMN-24489)."""
    tools: list[str] = []
    if draining_until is not None:
        stamp = (
            draining_until
            if draining_until.tzinfo is not None
            else draining_until.replace(tzinfo=UTC)
        )
        stamp = stamp.astimezone(UTC).replace(microsecond=0)
        tools.append(
            f"{DRAINING_UNTIL_TOOL_PREFIX}{stamp.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        )
    if lanes is not None:
        tools.append(LANES_READ_TOOL)
        tools.extend(f"{LANE_RUNNING_TOOL_PREFIX}{lane}" for lane in lanes)
    return tools


def linux_cpu_temp_c(hwmon_root: Path = _HWMON_ROOT) -> float | None:
    """The hottest CPU package reading under ``hwmon_root`` in degrees C, or None when no such sensor is there."""
    readings: list[float] = []
    try:
        chips = sorted(hwmon_root.iterdir())
    except OSError:
        return None
    for chip in chips:
        try:
            if (chip / "name").read_text().strip() not in _CPU_CHIPS:
                continue
            for label_file in sorted(chip.glob("temp*_label")):
                if label_file.read_text().strip().startswith(_CPU_LABELS):
                    value = (
                        chip / label_file.name.replace("_label", "_input")
                    ).read_text()
                    readings.append(int(value.strip()) / 1000.0)
        except (OSError, ValueError):
            continue
    return max(readings) if readings else None


class HostCapacityUnreadableError(RuntimeError):
    """A load, core or memory reading could not be taken."""


@dataclass(frozen=True)
class HostReading:
    cores: int
    load1: float
    mem_available_bytes: int
    tools: tuple[str, ...]
    #: The capacity inputs of OMN-23337; None when the platform gives no reading, and a None is never judged.
    mem_total_bytes: int | None = None
    swap_in_kb_s: float | None = None
    swap_out_kb_s: float | None = None
    #: Linux PSI ``some`` avg60 percent of CPU and I/O (OMN-24927); None where the file is absent or unparseable.
    cpu_psi_avg60: float | None = None
    io_psi_avg60: float | None = None


class ProtocolHostReader(Protocol):
    def read(self, tools: list[str]) -> HostReading: ...


def _search_path() -> str:
    extra = [str(Path(p).expanduser()) for p in _EXTRA_PATH]
    return os.pathsep.join([*extra, os.environ.get("PATH", "")])


def _linux_mem_available() -> int:
    text = Path("/proc/meminfo").read_text(encoding="utf-8")
    match = re.search(r"^MemAvailable:\s+(\d+)\s+kB", text, re.MULTILINE)
    if match is None:
        raise HostCapacityUnreadableError("MemAvailable is missing from /proc/meminfo")
    return int(match.group(1)) * 1024


def _linux_mem_total() -> int:
    text = Path("/proc/meminfo").read_text(encoding="utf-8")
    match = re.search(r"^MemTotal:\s+(\d+)\s+kB", text, re.MULTILINE)
    if match is None:
        raise HostCapacityUnreadableError("MemTotal is missing from /proc/meminfo")
    return int(match.group(1)) * 1024


def _darwin_mem_total() -> int:
    done = subprocess.run(
        ["sysctl", "-n", "hw.memsize"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if done.returncode != 0:
        raise HostCapacityUnreadableError(f"sysctl hw.memsize exited {done.returncode}")
    return int(done.stdout.strip())


def _linux_swap_pages() -> tuple[int, int] | None:
    """The cumulative pages swapped in and out, or None where ``/proc/vmstat`` has no counters."""
    try:
        text = Path("/proc/vmstat").read_text(encoding="utf-8")
    except OSError:
        return None
    found = {
        m.group(1): int(m.group(2))
        for m in re.finditer(r"^(pswpin|pswpout) (\d+)$", text, re.MULTILINE)
    }
    if "pswpin" not in found or "pswpout" not in found:
        return None
    return found["pswpin"], found["pswpout"]


def read_psi_avg60(
    resource: str,
    root: Path = Path("/proc/pressure"),
    line: Literal["some", "full"] = "some",
) -> float | None:
    """The ``line`` avg60 percent of ``<root>/<resource>``; None when the file is absent or unparseable (never zero)."""
    try:
        text = (root / resource).read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(rf"^{line}\b.*?\bavg60=(\d+(?:\.\d+)?)", text, re.MULTILINE)
    return float(match.group(1)) if match else None


def _darwin_mem_available() -> int:
    done = subprocess.run(
        ["vm_stat"], capture_output=True, text=True, timeout=10, check=False
    )
    if done.returncode != 0:
        raise HostCapacityUnreadableError(f"vm_stat exited {done.returncode}")
    page = re.search(r"page size of (\d+) bytes", done.stdout)
    counts: dict[str, int] = {}
    for label in ("Pages free", "Pages inactive", "Pages speculative"):
        match = re.search(rf"^{label}:\s+(\d+)\.", done.stdout, re.MULTILINE)
        if match is None:
            raise HostCapacityUnreadableError(f"vm_stat has no {label!r} line")
        counts[label] = int(match.group(1))
    if page is None:
        raise HostCapacityUnreadableError("vm_stat has no page size")
    return sum(counts.values()) * int(page.group(1))


def _claude_logged_in(path: str) -> bool:
    # Reads the login state (claude auth status); runs no inference.
    exe = shutil.which("claude", path=path)  # canonical-inference-ok: login check
    if exe is None:
        return False
    try:
        done = subprocess.run(
            [exe, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return re.search(r'"loggedIn":\s*true', done.stdout) is not None


def _gh_logged_in(path: str) -> bool:
    # Reads the login state (gh auth status); makes no API write.
    exe = shutil.which(_GH_BINARY, path=path)
    if exe is None:
        return False
    try:
        done = subprocess.run(
            [exe, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def installed_lane_guards(home: Path | None = None) -> tuple[str, ...]:
    """The sha256 of every lane guard installed under ``home`` (default: the user's home) whose bytes hash to
    the sha256 that names its directory. A missing directory, an unreadable file or an altered copy is left
    out; nothing here raises, because a host with no guard advertises none."""
    root = (home if home is not None else Path.home()) / _GUARD_DIR
    try:
        names = sorted(entry.name for entry in root.iterdir())
    except OSError:
        return ()
    found: list[str] = []
    for name in names:
        if _SHA256_RE.match(name) is None:
            continue
        try:
            data = (root / name / _GUARD_FILE).read_bytes()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() == name:
            found.append(name)
    return tuple(found)


class LocalHostReader:
    """Reads the host this process runs on."""

    def __init__(
        self,
        now: Callable[[], float] = time.monotonic,
        home: Path | None = None,
        hwmon_root: Path = _HWMON_ROOT,
    ) -> None:
        self._now = now
        self._home = home
        self._hwmon_root = hwmon_root
        self._logins: dict[str, tuple[float, bool]] = {}
        # The previous beat's swap counters: the rate is the change since the last read, so the first read has none.
        self._swap_seen: tuple[float, int, int] | None = None

    def _has_login(self, tool: str, path: str) -> bool:
        # A login changes rarely and the check spawns a process, so it is read at most once per
        # _LOGIN_TTL_SECONDS per tool rather than on every advertisement beat.
        stamp = self._now()
        cached = self._logins.get(tool)
        if cached is None or stamp - cached[0] > _LOGIN_TTL_SECONDS:
            check = _gh_logged_in if tool == GH_LOGIN_TOOL else _claude_logged_in
            cached = (stamp, check(path))
            self._logins[tool] = cached
        return cached[1]

    def read(self, tools: list[str]) -> HostReading:
        try:
            load1 = os.getloadavg()[0]
        except OSError as exc:
            raise HostCapacityUnreadableError(f"load average: {exc}") from exc
        cores = os.cpu_count() or 0
        if cores <= 0:
            raise HostCapacityUnreadableError("cpu count is unknown")
        system = platform.system()
        try:
            if system == "Linux":
                mem = _linux_mem_available()
            elif system == "Darwin":
                mem = _darwin_mem_available()
            else:
                raise HostCapacityUnreadableError(f"no memory reader for {system}")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise HostCapacityUnreadableError(f"available memory: {exc}") from exc
        try:
            mem_total = _linux_mem_total() if system == "Linux" else _darwin_mem_total()
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise HostCapacityUnreadableError(f"total memory: {exc}") from exc
        swap_in, swap_out = self._swap_rates(system)
        path = _search_path()
        found = tuple(
            sorted(
                tool
                for tool in tools
                if (
                    self._has_login(tool, path)
                    if tool in (CLAUDE_LOGIN_TOOL, GH_LOGIN_TOOL)
                    else shutil.which(tool, path=path) is not None
                )
            )
        )
        guards = tuple(
            f"{LANE_GUARD_TOOL_PREFIX}{sha}"
            for sha in installed_lane_guards(self._home)
        )
        temp = linux_cpu_temp_c(self._hwmon_root) if system == "Linux" else None
        heat = () if temp is None else (f"{CPU_TEMP_TOOL_PREFIX}{temp:.1f}",)
        stall = io_full_psi_tools() if system == "Linux" else ()
        return HostReading(
            cores=cores,
            load1=load1,
            mem_available_bytes=mem,
            tools=tuple(sorted({*found, *guards, *heat, *stall})),
            mem_total_bytes=mem_total,
            swap_in_kb_s=swap_in,
            swap_out_kb_s=swap_out,
            cpu_psi_avg60=read_psi_avg60("cpu") if system == "Linux" else None,
            io_psi_avg60=read_psi_avg60("io") if system == "Linux" else None,
        )

    def _swap_rates(self, system: str) -> tuple[float | None, float | None]:
        """Swap-in and swap-out in KB/s since the previous read; None on the first read and off Linux."""
        pages = _linux_swap_pages() if system == "Linux" else None
        if pages is None:
            return None, None
        stamp = self._now()
        previous, self._swap_seen = self._swap_seen, (stamp, *pages)
        if previous is None or stamp <= previous[0]:
            return None, None
        page_kb = os.sysconf("SC_PAGE_SIZE") / 1024
        seconds = stamp - previous[0]
        return (
            max(0, pages[0] - previous[1]) * page_kb / seconds,
            max(0, pages[1] - previous[2]) * page_kb / seconds,
        )


__all__ = [
    "CLAUDE_LOGIN_TOOL",
    "CLONE_ROOT_READ_TOOL",
    "CLONE_WRITABLE_TOOL_PREFIX",
    "CPU_TEMP_TOOL_PREFIX",
    "DISK_WATERMARK_PAGE_TOOL",
    "DISK_WATERMARK_VOLUME_TOOL_PREFIX",
    "GH_LOGIN_TOOL",
    "IO_FULL_PSI_TOOL_PREFIX",
    "LANE_GUARD_TOOL_PREFIX",
    "RUN_ROOT_WRITABLE_TOOL_PREFIX",
    "HostCapacityUnreadableError",
    "HostReading",
    "LocalHostReader",
    "ProtocolHostReader",
    "clone_writable_from_tools",
    "cpu_temp_from_tools",
    "default_registry_root",
    "default_run_root",
    "disk_watermark_paged",
    "disk_watermark_reason",
    "draining_until_from_tools",
    "installed_lane_guards",
    "io_full_psi_from_tools",
    "io_full_psi_tools",
    "linux_cpu_temp_c",
    "read_clone_tools",
    "read_run_root_writable",
    "run_root_writable_from_tools",
    "running_lanes_from_tools",
    "tools_for_drain_and_lanes",
]
