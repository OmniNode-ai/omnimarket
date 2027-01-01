# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install the serve and clone-refresh serve user units of a Linux pool host (OMN-23365).

Moved from the private host installer's ``lab-work-serve-systemd`` unit. The unit structure is declared in this node's
contract and its private names in this node's overlay; the host's values (bus lane, rank penalty, unit slots, declared
clones) are its row of the lab_hosts overlay, and ``ONEX_SKILL_OVERLAY_ROOTS`` for the serve comes from this node's
overlay, so a serve started from a registry root reads the overlays (the host_capacity overlay among them) a lane reads.

The declared ``system-volume`` step (OMN-28167) grows the host's system volume online to the size its row states.
"""

from __future__ import annotations

import getpass
import json
import os
import plistlib
import re
import shlex
import socket
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.handlers.work_root_volume_bar import (
    VolumeReader,
    WorkRootVolumeError,
    read_live_volume,
    refuse_work_root_over_bar,
)
from omnimarket.handlers.worktree_root_link import (
    WorktreeRootPlan,
    WorktreeRootRefusalError,
    apply_worktree_root,
    plan_worktree_root,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_host_installer_serve_units.models.model_serve_units import (
    ModelServeUnitsOverlay,
    ModelServeUnitsRequest,
    ModelServeUnitsResult,
    ModelSystemVolumeReading,
    ModelUnitDeclaration,
)

NODE_DIR = Path(__file__).resolve().parents[1]
REGISTRY_ROOT_PREFIX = "$OMNI_HOME/"
SKILL_OVERLAY_ROOTS_ENV = "ONEX_SKILL_OVERLAY_ROOTS"
LOG_TAIL_LINES = 20
GIB = 1024**3

Runner = Callable[..., "subprocess.CompletedProcess[str]"]
HostsLoader = Callable[[], ModelLabHostsTable]
OverlayLoader = Callable[[], ModelServeUnitsOverlay]


def run_command(
    argv: Sequence[str], cwd: Path | None = None, unset: Sequence[str] = ()
) -> subprocess.CompletedProcess[str]:
    environment = {k: v for k, v in os.environ.items() if k not in unset}
    try:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
            cwd=cwd,
            env=environment,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


def load_node_overlay() -> ModelServeUnitsOverlay:
    """This node's overlay, found under ``ONEX_SKILL_OVERLAY_ROOTS``; there is no packaged fallback."""
    return load_structured_overlay(
        "node_host_installer_serve_units", ModelServeUnitsOverlay
    )


class RefusalError(Exception):
    """A request this node declines, with the exit status and the typed reason the result carries."""

    def __init__(self, code: int, reason: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.reason = reason


class FailureError(Exception):
    """A host command that failed after the node began to write; the result carries its status."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def load_contract(contract_path: Path | None = None) -> dict[str, Any]:
    return dict(
        yaml.safe_load((contract_path or NODE_DIR / "contract.yaml").read_text("utf-8"))
    )


def expand(value: str, registry_root: str) -> str:
    """Expand the declared registry-root prefix; a systemd environment file has no shell."""
    if value.startswith(REGISTRY_ROOT_PREFIX):
        return f"{registry_root}/{value[len(REGISTRY_ROOT_PREFIX) :]}"
    return value


def _quoted_env_value(argv: str) -> str:
    return '"' + argv.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _lines_of(text: str) -> dict[str, str]:
    """The ``NAME=value`` lines of a rendered environment file, its comment lines left out."""
    return dict(
        line.split("=", 1)
        for line in text.splitlines()
        if "=" in line and not line.startswith("#")
    )


def _elapsed_seconds(etime: str) -> int | None:
    """``ps -o etime=`` as seconds: ``[[dd-]hh:]mm:ss``, or bare seconds."""
    found = re.fullmatch(r"(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)|(\d+)", etime)
    if found is None:
        return None
    if found.group(5) is not None:
        return int(found.group(5))
    days, hours, minutes, seconds = (int(g or 0) for g in found.groups()[:4])
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def _gib(value: int) -> str:
    return f"{value / GIB:.2f} GiB"


def _tail(path: Path, lines: int) -> str:
    return "".join(
        path.read_text(encoding="utf-8", errors="replace").splitlines(True)[-lines:]
    )


UNLOAD_POLLS = 20
UNLOAD_POLL_SECONDS = 0.5


class HandlerServeUnits:
    """Render and install the serve units; every host command goes through the injected runner."""

    def __init__(
        self,
        *,
        run: Runner = run_command,
        hosts: HostsLoader = resolve_lab_hosts_table,
        overlay: OverlayLoader = load_node_overlay,
        user: Callable[[], str] = getpass.getuser,
        contract_path: Path | None = None,
        volume: VolumeReader = read_live_volume,
        uid: Callable[[], int] = os.getuid,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        machine: Callable[[], str] = socket.gethostname,
    ) -> None:
        self._machine = machine
        self._sleep = sleep
        self._volume = volume
        self._uid = uid
        self._clock = clock
        self._run = run
        self._hosts = hosts
        self._overlay = overlay
        self._user = user
        self._contract = load_contract(contract_path)

    # -- entry --------------------------------------------------------------------------------

    def handle(self, request: ModelServeUnitsRequest) -> ModelServeUnitsResult:
        try:
            if request.unit == "system-volume":
                return self._system_volume(request)
            if request.unit == "serve-drop-ins":
                return self._serve_drop_ins(request)
            declared = self._overlay()
            if request.platform == "launchd" and request.mode in (
                "status",
                "uninstall",
            ):
                return self._launchd_status_or_uninstall(request, declared)
            if request.mode == "status":
                return self._status(request, declared)
            if request.mode == "uninstall":
                return self._uninstall(request, declared)
            return self._install(request, declared)
        except RefusalError as exc:
            return ModelServeUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="refused",
                exit_code=exc.code,
                reason=exc.reason,
                stderr=f"{exc}\n",
            )
        except FailureError as exc:
            return ModelServeUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="failure",
                exit_code=exc.code,
                reason="host-command-failed",
                stderr=f"{exc}\n",
                changed=True,
            )

    # -- declared pieces ----------------------------------------------------------------------

    @property
    def _unit(self) -> dict[str, Any]:
        return dict(self._contract["unit"])

    @staticmethod
    def _declared_units(
        declared: ModelServeUnitsOverlay,
    ) -> list[tuple[str, ModelUnitDeclaration]]:
        """The units in install order, each with the role that names its template."""
        units = [("serve", declared.serve), ("clone_refresh", declared.clone_refresh)]
        units.extend(("serve", entry) for entry in declared.lane_serves)
        return units

    def _template(self, role: str, entry: ModelUnitDeclaration) -> bytes:
        text = (NODE_DIR / str(self._unit["templates"][role])).read_text("utf-8")
        for placeholder, value in (
            ("__ENV_FILE__", entry.env_file),
            ("__LOG_DIRECTORY__", entry.log_directory),
            ("__SYSLOG_IDENTIFIER__", entry.name.removesuffix(".service")),
        ):
            text = text.replace(placeholder, value)
        return text.encode("utf-8")

    def _checked(self, argv: list[str]) -> str:
        done = self._run(argv)
        if done.returncode:
            raise FailureError(
                done.returncode,
                f"{' '.join(argv)} exited {done.returncode}: {done.stderr}",
            )
        return done.stdout or ""

    # -- system volume ------------------------------------------------------------------------

    def _system_volume(self, request: ModelServeUnitsRequest) -> ModelServeUnitsResult:
        """Grow the volume mounted at the declared mount to the row's size, or say why not (OMN-28167)."""
        if request.platform == "launchd":
            raise RefusalError(
                64,
                "system-volume-linux-only",
                "the system volume step is for a Linux logical volume",
            )
        if request.mode == "uninstall":
            raise RefusalError(
                64,
                "system-volume-never-shrinks",
                "a grown volume is never shrunk, so there is nothing to uninstall",
            )
        row, _ = self._row(request)
        if row.system_volume_gib is None:
            raise RefusalError(
                2,
                "no-system-volume-size",
                f"lab host {row.name!r} declares no system_volume_gib",
            )
        machine = self._machine()
        if machine not in {row.name, *row.hostnames}:
            raise RefusalError(
                2,
                "wrong-host",
                f"this machine is {machine!r}, which is not {row.name!r} or one of its declared hostnames",
            )
        section = dict(self._contract["system_volume"])
        before = self._read_system_volume(section, row.system_volume_gib * GIB)
        head = (
            f"system volume {before.volume} ({before.filesystem}): current {_gib(before.current_bytes)}, "
            f"wanted {_gib(before.wanted_bytes)}, volume group {before.volume_group} has "
            f"{_gib(before.volume_group_free_bytes)} free"
        )
        grower = section["grow_online"].get(before.filesystem)
        if grower is None:
            raise RefusalError(
                65,
                "filesystem-does-not-grow-online",
                f"filesystem {before.filesystem} is not declared to grow online; {head}",
            )
        growth = before.wanted_bytes - before.current_bytes
        if growth < 0:
            raise RefusalError(65, "system-volume-would-shrink", head)
        if growth > before.volume_group_free_bytes:
            raise RefusalError(75, "volume-group-free-too-small", head)

        def result(
            reading: ModelSystemVolumeReading, stdout: str, changed: bool
        ) -> ModelServeUnitsResult:
            return ModelServeUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="success",
                stdout=stdout,
                changed=changed,
                system_volume=reading,
            )

        if request.mode != "install":
            return result(before, f"{head}\n", growth > 0)
        values = {
            "mount": str(section["mount"]),
            "volume": before.volume,
            "bytes": str(before.wanted_bytes),
        }
        if growth:
            self._checked(self._privileged(section["extend"], values))
        # Run even when the volume has its size already, so a later run finishes a filesystem an earlier one left small.
        self._checked(self._privileged(grower, values))
        try:
            after = self._read_system_volume(section, before.wanted_bytes)
        except RefusalError as exc:
            raise FailureError(1, f"the size could not be read back: {exc}") from exc
        sizes = f"read back {_gib(after.current_bytes)}, filesystem {_gib(after.filesystem_bytes)}"
        if after.current_bytes < after.wanted_bytes or (
            growth and after.filesystem_bytes <= before.filesystem_bytes
        ):
            raise FailureError(1, f"the volume did not grow; {sizes}")
        changed = (after.current_bytes, after.filesystem_bytes) != (
            before.current_bytes,
            before.filesystem_bytes,
        )
        note = "" if changed else "no change\n"
        return result(after, f"{head}\n{sizes}\n{note}", changed)

    def _privileged(self, template: Sequence[str], values: dict[str, str]) -> list[str]:
        """A declared command with its values filled in, run through ``sudo -n`` when the caller is not root."""
        prefix = ["sudo", "-n"] if self._uid() != 0 else []
        return prefix + [str(part).format(**values) for part in template]

    def _read_system_volume(
        self, section: dict[str, Any], wanted: int
    ) -> ModelSystemVolumeReading:
        """What is mounted at the declared mount and the logical volume under it; anything unread is refused."""
        mount = str(section["mount"])
        argv = self._privileged(section["read_mount"], {"mount": mount})
        done = self._run(argv)
        try:
            if done.returncode:
                raise ValueError(done.stderr)
            mounted = json.loads(done.stdout)["filesystems"][0]
            argv = self._privileged(
                section["read_volume"], {"device": str(mounted["source"])}
            )
            done = self._run(argv)
            if done.returncode:
                raise ValueError(done.stderr)
            volume = json.loads(done.stdout)["report"][0]["lv"][0]
            return ModelSystemVolumeReading(
                volume=volume["lv_path"],
                volume_group=volume["vg_name"],
                filesystem=mounted["fstype"],
                current_bytes=int(volume["lv_size"]),
                wanted_bytes=wanted,
                volume_group_free_bytes=int(volume["vg_free"]),
                filesystem_bytes=int(mounted["size"]),
            )
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise RefusalError(
                66,
                "system-volume-unreadable",
                f"{' '.join(argv)} gave no logical volume reading: {exc}",
            ) from exc

    # -- host values --------------------------------------------------------------------------

    def _row(self, request: ModelServeUnitsRequest) -> tuple[ModelLabHostRow, str]:
        table = self._hosts()
        row = next((h for h in table.hosts if h.name == request.host_name), None)
        if row is None:
            raise RefusalError(
                2,
                "unknown-host",
                f"unknown host {request.host_name!r}; known hosts: "
                f"{', '.join(h.name for h in table.hosts)}",
            )
        if table.bus_lane is None:
            raise RefusalError(
                2, "no-bus-lane", "the lab_hosts overlay declares no bus_lane"
            )
        if row.local and request.platform == "systemd":
            raise RefusalError(
                64,
                "local-host",
                f"{row.name} is the launching host (local: true) and is served by launchd, not systemd",
            )
        return row, table.bus_lane

    def _roots(
        self, request: ModelServeUnitsRequest, declared: ModelServeUnitsOverlay
    ) -> str:
        roots = tuple(request.skill_overlay_roots) or tuple(
            expand(root, request.registry_root)
            for root in declared.skill_overlay_roots.get(request.host_name, ())
        )
        if not roots:
            raise RefusalError(
                66,
                "no-skill-overlay-roots",
                f"the node overlay declares no skill_overlay_roots for host {request.host_name}; "
                "add them there or name them in the request",
            )
        for root in roots:
            if os.pathsep in root:
                raise RefusalError(
                    65,
                    "skill-overlay-root-invalid",
                    f"{SKILL_OVERLAY_ROOTS_ENV} root {root} holds a path separator",
                )
            if not Path(root).is_dir():
                raise RefusalError(
                    66,
                    "skill-overlay-root-missing",
                    f"{SKILL_OVERLAY_ROOTS_ENV} root {root} is not a directory",
                )
        return os.pathsep.join(roots)

    def _lane_values(
        self,
        row: ModelLabHostRow,
        registry_root: str,
        declared: ModelServeUnitsOverlay,
    ) -> dict[str, str]:
        clones = {clone.repo: clone.path for clone in row.clones}
        wanted = declared.lane_environment
        lane_repos = {spec.repo for spec in wanted.values()}
        if not (row.available and lane_repos & clones.keys()):
            return {}
        gaps = [name for name, spec in wanted.items() if spec.repo not in clones]
        if gaps:
            raise RefusalError(
                2,
                "lane-clone-missing",
                f"lab host {row.name!r} takes lanes but declares no clone to derive "
                f"{', '.join(gaps)} from",
            )
        values: dict[str, str] = {}
        for name, spec in wanted.items():
            base = expand(clones[spec.repo], registry_root)
            values[name] = f"{base}/{spec.inside}" if spec.inside else base
        return values

    def _knowledge_base(
        self,
        request: ModelServeUnitsRequest,
        row: ModelLabHostRow,
        declared: ModelServeUnitsOverlay,
    ) -> str:
        path = request.knowledge_base_path or ""
        if not path:
            repo = declared.knowledge_base.repo
            path = next(
                (
                    expand(c.path, request.registry_root)
                    for c in row.clones
                    if c.repo == repo
                ),
                "",
            )
        if path and not (Path(path) / ".git").is_dir():
            raise RefusalError(
                66,
                "knowledge-base-not-a-clone",
                f"{declared.knowledge_base_variable}={path} is not a clone (no .git directory)",
            )
        return path

    # -- install ------------------------------------------------------------------------------

    def _install(
        self, request: ModelServeUnitsRequest, declared: ModelServeUnitsOverlay
    ) -> ModelServeUnitsResult:
        unit = self._unit
        python = f"{request.serve_root}/{unit['serve_python']}"
        if not os.access(python, os.X_OK):
            raise RefusalError(
                66, "serve-python-missing", f"{python} is not executable"
            )
        row, bus_lane = self._row(request)
        for lane_serve in declared.lane_serves:
            if lane_serve.bus_lane == bus_lane:
                raise RefusalError(
                    2,
                    "lane-serve-duplicates-table-lane",
                    f"lane serve {lane_serve.name!r} runs on bus lane {lane_serve.bus_lane!r}, the same as the lab_hosts table",
                )
        overlay_roots = self._roots(request, declared)
        for _role, entry in self._declared_units(declared):
            probe = self._run(
                [python, "-c", f"import {entry.import_probe}"],
                cwd=Path(request.serve_root) / str(unit["serve_cwd"]),
                unset=("PYTHONPATH",),
            )
            if probe.returncode:
                raise RefusalError(
                    66,
                    "import-probe-failed",
                    f"{python} cannot import {entry.import_probe} (update the serve root's omnimarket)",
                )
        kb_path = self._knowledge_base(request, row, declared)
        lane_values = self._lane_values(row, request.registry_root, declared)
        work_root = self._work_root(request, row)
        lane_roots = self._lane_roots(row)
        try:
            worktrees = plan_worktree_root(
                request.registry_root, row.lab_worktree_root, volume=self._volume
            )
        except WorktreeRootRefusalError as exc:
            raise RefusalError(exc.code, exc.reason, str(exc)) from exc
        texts = self._render(
            request,
            declared,
            row,
            bus_lane,
            overlay_roots,
            kb_path,
            lane_values,
            work_root,
            lane_roots,
        )
        if request.mode == "dry-run":
            if request.platform == "launchd":
                texts = self._plists(request, declared, texts)
            stdout = "".join(texts.values())
            changed = False
            if request.platform != "launchd":
                for _role, entry in self._declared_units(declared):
                    for drop_in, root in self._stale_drop_ins(request, entry):
                        stdout += f"would retire drop-in: {drop_in} (takes code from {root})\n"
                        changed = True
            return ModelServeUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="success",
                stdout=stdout,
                changed=changed,
                environments=texts,
                worktree_root=worktrees.state(dry_run=True),
            )
        if request.platform == "launchd":
            return self._write_launchd(request, declared, texts, work_root, worktrees)
        user = self._user()
        linger = self._run(["loginctl", "show-user", user, "-p", "Linger", "--value"])
        if (linger.stdout or "").rstrip("\n") != "yes":
            raise RefusalError(
                69,
                "linger-off",
                f"linger is off; run: sudo loginctl enable-linger {user}",
            )
        return self._write(request, declared, texts, work_root, worktrees)

    def _work_root(self, request: ModelServeUnitsRequest, row: ModelLabHostRow) -> Path:
        """The serve unit's lane work root: the host row's declared root, else the home directory's, refused above the volume bar."""
        root = (
            Path(row.lab_work_root)
            if row.lab_work_root
            else Path(request.home) / str(self._unit["work_directory"])
        )
        try:
            refuse_work_root_over_bar(root, reader=self._volume)
        except WorkRootVolumeError as exc:
            raise RefusalError(75, "work-root-volume-over-bar", str(exc)) from exc
        return root

    def _lane_roots(self, row: ModelLabHostRow) -> list[str]:
        """The serve environment lines for the row's declared temp and cache roots, each refused above the volume bar."""
        lines: list[str] = []
        for key, declared, reason in (
            ("TMPDIR", row.lab_tmp_root, "tmp-root-volume-over-bar"),
            ("XDG_CACHE_HOME", row.lab_cache_root, "cache-root-volume-over-bar"),
        ):
            if declared is None:
                continue
            try:
                refuse_work_root_over_bar(Path(declared), reader=self._volume)
            except WorkRootVolumeError as exc:
                raise RefusalError(75, reason, str(exc)) from exc
            lines.append(f"{key}={declared}")
            if key == "XDG_CACHE_HOME":
                lines.append(f"UV_CACHE_DIR={declared}/uv")
        return lines

    def _render(
        self,
        request: ModelServeUnitsRequest,
        declared: ModelServeUnitsOverlay,
        row: ModelLabHostRow,
        bus_lane: str,
        overlay_roots: str,
        kb_path: str,
        lane_values: dict[str, str],
        work_root: Path,
        lane_roots: list[str],
    ) -> dict[str, str]:
        unit = self._unit
        path = str(
            unit["launchd"]["path"] if request.platform == "launchd" else unit["path"]
        ).format(home=request.home)
        root = request.registry_root

        def header(entry: ModelUnitDeclaration) -> str:
            return str(unit["header"]).format(ticket=entry.ticket)

        def lab_lines(lane: str, lane_work_root: str) -> list[str]:
            lines = [
                f"OMNIBASE_PATH={request.serve_root}",
                f"LAB_WORK_HOST_NAME={row.name}",
                f"LAB_WORK_BUS_LANE={lane}",
                f"LAB_WORK_RANK_PENALTY={row.penalty:g}",
            ]
            if row.unit_slots is not None:
                lines.append(f"LAB_WORK_MAX_UNITS={row.unit_slots}")
            if lane_values:
                lines.append(f"OMNI_HOME={root}")
                lines.extend(f"{key}={value}" for key, value in lane_values.items())
            lines.append(f"{SKILL_OVERLAY_ROOTS_ENV}={overlay_roots}")
            lines.append(f"LAB_WORK_ROOT={lane_work_root}")
            lines.extend(lane_roots)
            lines.append(f"PATH={path}")
            return lines

        lab = lab_lines(bus_lane, str(work_root))

        sync = _quoted_env_value(
            shlex.join(["python3", f"{root}/{unit['sync_engine']}", "sync", "--repo"])
            + " {repo}"
        )
        clone = [
            f"OMNIBASE_PATH={request.serve_root}",
            f"CLONE_REFRESH_HOST_NAME={row.name}",
            f"CLONE_REFRESH_BUS_LANE={bus_lane}",
            f"CLONE_REFRESH_SYNC_COMMAND={sync}",
            f"OMNI_HOME={root}",
            f"ONEX_STATE_DIR={root}/.onex_state",
        ]
        if kb_path:
            clone.append(f"{declared.knowledge_base_variable}={kb_path}")
        if "ONEX_WORKSPACE_CONFIG_ROOT" in lane_values:
            clone.append(
                f"ONEX_WORKSPACE_CONFIG_ROOT={lane_values['ONEX_WORKSPACE_CONFIG_ROOT']}"
            )
        clone.append(f"PATH={path}")
        texts = {
            Path(declared.serve.env_file).name: header(declared.serve)
            + "".join(f"{line}\n" for line in lab),
            Path(declared.clone_refresh.env_file).name: header(declared.clone_refresh)
            + "".join(f"{line}\n" for line in clone),
        }
        for entry in declared.lane_serves:
            texts[Path(entry.env_file).name] = header(entry) + "".join(
                f"{line}\n"
                for line in lab_lines(
                    entry.bus_lane, f"{request.home}/{entry.work_directory}"
                )
            )
        return texts

    def _drop_in_worktree_root(self, path: Path) -> str | None:
        """The first lane-worktree root a drop-in names, or None (OMN-24239).

        A hand-written rollback drop-in outlived its lane and the installer never read ``<unit>.d``;
        a root counts when a path segment is exactly ``omni_worktrees``.
        """
        try:
            raw = path.read_text("utf-8", errors="replace")
        except OSError:
            return None
        lines: list[str] = []
        pending = ""
        for line in raw.splitlines():
            pending += line
            if pending.rstrip().endswith("\\"):
                pending = pending.rstrip()[:-1] + " "
                continue
            lines.append(pending)
            pending = ""
        if pending:
            lines.append(pending)
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", ";")) or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            roots: list[str] = []
            if key == "WorkingDirectory":
                candidate = value.strip()
                if len(candidate) >= 2 and candidate[0] == '"' and candidate[-1] == '"':
                    candidate = candidate[1:-1]
                roots = [candidate.removeprefix("-")]
            elif key == "Environment":
                try:
                    words = shlex.split(value)
                except ValueError:
                    words = value.split()
                for word in words:
                    if "=" not in word:
                        continue
                    name, paths = word.split("=", 1)
                    if name in ("PYTHONPATH", "OMNIBASE_PATH"):
                        roots.extend(paths.split(":"))
            elif key.startswith("Exec"):
                try:
                    words = shlex.split(value.lstrip("-@:+!"))
                except ValueError:
                    words = value.lstrip("-@:+!").split()
                if words:
                    roots.append(words[0])
                    for index, word in enumerate(words[:-1]):
                        if word in ("--repo-root", "--project", "--directory"):
                            roots.append(words[index + 1])
            for root in roots:
                if root and "omni_worktrees" in Path(root).parts:
                    return root
        return None

    def _stale_drop_ins(
        self, request: ModelServeUnitsRequest, entry: ModelUnitDeclaration
    ) -> list[tuple[Path, str]]:
        """Stale drop-ins for one declared unit, sorted by path (OMN-24239)."""
        folder = (
            Path(request.home) / str(self._unit["unit_directory"]) / f"{entry.name}.d"
        )
        if not folder.is_dir():
            return []
        stale: list[tuple[Path, str]] = []
        for path in sorted(folder.glob("*.conf")):
            root = self._drop_in_worktree_root(path)
            if root is not None:
                stale.append((path, root))
        return stale

    def _retire_drop_ins(self, stale: list[tuple[Path, str]]) -> str:
        """Rename each stale drop-in beside itself, so systemd stops reading it and a person can restore it."""
        out = ""
        for drop_in, root in stale:
            new_path = drop_in.with_name(f"{drop_in.name}.retired-{int(self._clock())}")
            drop_in.rename(new_path)
            out += f"retired drop-in: {drop_in} (took code from {root}; kept as {new_path.name})\n"
        return out

    def _serve_drop_ins(self, request: ModelServeUnitsRequest) -> ModelServeUnitsResult:
        """Retire lane-worktree drop-ins only: no unit, environment file or work root is written (OMN-24239)."""
        if request.platform == "launchd":
            raise RefusalError(
                65, "serve-drop-ins-systemd-only", "serve-drop-ins is systemd only"
            )
        if request.mode == "uninstall":
            raise RefusalError(
                65,
                "serve-drop-ins-never-restores",
                "a retired drop-in is kept beside the unit; restore it by hand",
            )
        declared = self._overlay()
        held: list[str] = []
        lines: list[str] = []
        changed = False
        for _role, entry in self._declared_units(declared):
            stale = self._stale_drop_ins(request, entry)
            if not stale:
                continue
            if request.mode == "status":
                for drop_in, root in stale:
                    lines.append(
                        f"lane-worktree drop-in: {drop_in} (takes code from {root})\n"
                    )
            elif request.mode == "dry-run":
                for drop_in, root in stale:
                    lines.append(
                        f"would retire drop-in: {drop_in} (takes code from {root})\n"
                    )
                changed = True
            else:
                was_active = self._is_active(entry)
                if was_active and self._work_units(entry):
                    held.append(
                        f"held: {entry.name} runs lab work units and a drop-in takes code from a lane worktree; install again when idle\n"
                    )
                    continue
                lines.append(self._retire_drop_ins(stale))
                changed = True
                self._checked(["systemctl", "--user", "daemon-reload"])
                if was_active:
                    self._checked(["systemctl", "--user", "restart", entry.name])
        stdout = "".join([*held, *lines]) or "no change\n"
        return ModelServeUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="success",
            reason="serve-restart-held" if held else "",
            stdout=stdout,
            changed=changed,
        )

    def _write(
        self,
        request: ModelServeUnitsRequest,
        declared: ModelServeUnitsOverlay,
        texts: dict[str, str],
        work_root: Path,
        worktrees: WorktreeRootPlan,
    ) -> ModelServeUnitsResult:
        unit = self._unit
        home = Path(request.home)
        unit_dir = home / str(unit["unit_directory"])
        unit_dir.mkdir(parents=True, exist_ok=True)
        work_root.mkdir(parents=True, exist_ok=True)
        linked = apply_worktree_root(worktrees)
        for lane_serve in declared.lane_serves:
            (home / lane_serve.work_directory).mkdir(parents=True, exist_ok=True)
        changed, out = False, ""
        held: list[str] = []
        for role, entry in self._declared_units(declared):
            env_file = home / entry.env_file
            env_file.parent.mkdir(parents=True, exist_ok=True)
            (home / entry.log_directory).mkdir(parents=True, exist_ok=True)
            env_text = texts[env_file.name]
            template = self._template(role, entry)
            destination = unit_dir / entry.name
            env_differs = (
                not env_file.is_file() or env_file.read_text("utf-8") != env_text
            )
            unit_differs = (
                not destination.is_file() or destination.read_bytes() != template
            )
            rewritten = env_differs or unit_differs
            installed = env_file.is_file() or destination.is_file()
            stale = self._stale_drop_ins(request, entry)
            if (
                ((rewritten and installed) or stale)
                and self._is_active(entry)
                and self._work_units(entry)
            ):
                # Nothing is written, so the next install sees the same difference and applies it.
                why = (
                    "a drop-in takes code from a lane worktree"
                    if stale
                    else "its unit or environment file differs"
                )
                held.append(
                    f"held: {entry.name} runs lab work units and {why}; install again when idle\n"
                )
                continue
            out += self._retire_drop_ins(stale)
            retired = bool(stale)
            if retired:
                changed = True
            if env_differs:
                env_file.write_text(env_text, encoding="utf-8")
            if unit_differs:
                destination.write_bytes(template)
                destination.chmod(0o644)
            if rewritten or retired:
                changed = True
                self._checked(["systemctl", "--user", "daemon-reload"])
            self._checked(["systemctl", "--user", "enable", entry.name])
            running = self._is_active(entry)
            behind = (
                running
                and not (rewritten or retired)
                and self._behind_clone(request, entry)
            )
            if behind and self._work_units(entry):
                held.append(
                    f"held: {entry.name} runs lab work units and started before its clone's HEAD; install again when idle\n"
                )
                behind = False
            if rewritten or retired or not running or behind:
                self._checked(["systemctl", "--user", "restart", entry.name])
                changed = True
            out += self._checked(
                ["systemctl", "--user", "status", entry.name, "--no-pager"]
            )
        out = "".join(held) + out
        if not changed and not held:
            out = "no change\n" + out
        return ModelServeUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="success",
            reason="serve-restart-held" if held else "",
            stdout=out,
            changed=changed or linked,
            environments=texts,
            worktree_root=worktrees.state(dry_run=False),
        )

    def _is_active(self, entry: ModelUnitDeclaration) -> bool:
        done = self._run(["systemctl", "--user", "is-active", entry.name])
        return (done.stdout or "").strip() == "active"

    def _unit_value(self, unit_name: str, prop: str) -> str:
        done = self._run(
            [
                "systemctl",
                "--user",
                "show",
                "--timestamp=unix",
                "-p",
                prop,
                "--value",
                unit_name,
            ]
        )
        return (done.stdout or "").strip()

    def _behind_clone(
        self, request: ModelServeUnitsRequest, entry: ModelUnitDeclaration
    ) -> bool:
        """Whether the running unit started before its serve clone's HEAD was committed or checked out, so it runs older code.

        A service that stays up never reloads what a merge brought into its clone, and the unit files did not change, so
        without this an install of an up-to-date unit restarted nothing (OMN-19998). A reading that cannot be made
        counts as not behind: no restart on a guess.
        """
        started = self._unit_value(entry.name, "ExecMainStartTimestamp").removeprefix(
            "@"
        )
        stamp = self._clone_head_time(request)
        return started.isdigit() and stamp is not None and int(started) < stamp

    def _clone_head_time(self, request: ModelServeUnitsRequest) -> int | None:
        head = self._run(
            [
                "git",
                "-C",
                f"{request.serve_root}/omnimarket",
                "log",
                "-1",
                "--format=%ct",
                "HEAD",
            ]
        )
        stamp = (head.stdout or "").strip()
        if not stamp.isdigit():
            return None
        # A checkout takes a commit after it was made, and a serve started in between runs the code before it.
        moved = self._run(
            [
                "git",
                "-C",
                f"{request.serve_root}/omnimarket",
                "reflog",
                "show",
                "-1",
                "--date=unix",
                "--format=%gd",
                "HEAD",
            ]
        )
        found = re.fullmatch(r"HEAD@\{(\d+)\}", (moved.stdout or "").strip())
        return max(int(stamp), int(found.group(1))) if found else int(stamp)

    def _work_units(self, entry: ModelUnitDeclaration) -> bool:
        """Whether the unit's serve has a child process: a running lab work unit a restart would cut off.

        A reading that cannot be made counts as busy.
        """
        pid = self._unit_value(entry.name, "MainPID")
        if pid == "0":
            return False
        return not pid.isdigit() or self._children(int(pid))

    # -- launchd (macOS host) -------------------------------------------------------------------

    def _launchd_units(
        self, declared: ModelServeUnitsOverlay
    ) -> list[tuple[str, ModelUnitDeclaration]]:
        """The units a launchd host runs: the serve and its lane serves; the clone refresh is a systemd unit only."""
        return [
            (role, e) for role, e in self._declared_units(declared) if role == "serve"
        ]

    def _label(self, entry: ModelUnitDeclaration) -> str:
        launchd = self._unit["launchd"]
        name = entry.name.removesuffix(".service").removeprefix(
            str(launchd["label_strip_prefix"])
        )
        return f"{launchd['label_prefix']}.{name}"

    def _plists(
        self,
        request: ModelServeUnitsRequest,
        declared: ModelServeUnitsOverlay,
        texts: dict[str, str],
    ) -> dict[str, str]:
        """One property list per launchd unit, its environment the lines of the rendered environment file."""
        launchd = self._unit["launchd"]
        plists: dict[str, str] = {}
        for _role, entry in self._launchd_units(declared):
            environment = _lines_of(texts[Path(entry.env_file).name])
            log = f"{request.home}/{entry.log_directory}/serve.log"
            document = {
                "Label": self._label(entry),
                "ProgramArguments": ["/bin/bash", "-c", str(launchd["command"])],
                "EnvironmentVariables": environment,
                "RunAtLoad": True,
                "KeepAlive": True,
                "ThrottleInterval": int(launchd["throttle_interval"]),
                "StandardOutPath": log,
                "StandardErrorPath": log,
            }
            plists[f"{self._label(entry)}.plist"] = plistlib.dumps(document).decode()
        return plists

    def _domain(self) -> str:
        return f"gui/{self._uid()}"

    def _serve_pid(self, label: str) -> int | None:
        """The serve's pid (0: loaded, not running), or None when launchd has not loaded the label."""
        done = self._run(["launchctl", "print", f"{self._domain()}/{label}"])
        if done.returncode:
            return None
        found = re.search(r"^\s*pid = (\d+)", done.stdout or "", re.MULTILINE)
        return int(found.group(1)) if found else 0

    def _await_unloaded(self, label: str) -> None:
        """``launchctl bootout`` returns before the label is gone, and a bootstrap of a label still loaded fails with 5."""
        for _ in range(UNLOAD_POLLS):
            if self._serve_pid(label) is None:
                return
            self._sleep(UNLOAD_POLL_SECONDS)
        raise FailureError(
            5,
            f"launchd label {label} is still loaded {UNLOAD_POLLS} polls after bootout",
        )

    def _started_at(self, pid: int) -> float | None:
        """When the process began, from its elapsed time (macOS ps has no etimes)."""
        done = self._run(["ps", "-o", "etime=", "-p", str(pid)])
        elapsed = _elapsed_seconds((done.stdout or "").strip())
        return None if elapsed is None else self._clock() - elapsed

    def _launchd_behind_clone(self, request: ModelServeUnitsRequest, pid: int) -> bool:
        started = self._started_at(pid)
        stamp = self._clone_head_time(request)
        return started is not None and stamp is not None and started < stamp

    def _children(self, pid: int) -> bool:
        """``pgrep`` exits 1 for no match; any other non-zero status is no reading, which counts as busy."""
        done = self._run(["pgrep", "-P", str(pid)])
        return done.returncode != 1 and (
            done.returncode != 0 or bool((done.stdout or "").strip())
        )

    def _write_launchd(
        self,
        request: ModelServeUnitsRequest,
        declared: ModelServeUnitsOverlay,
        texts: dict[str, str],
        work_root: Path,
        worktrees: WorktreeRootPlan,
    ) -> ModelServeUnitsResult:
        home = Path(request.home)
        agents = home / str(self._unit["launchd"]["agents_directory"])
        agents.mkdir(parents=True, exist_ok=True)
        work_root.mkdir(parents=True, exist_ok=True)
        linked = apply_worktree_root(worktrees)
        for lane_serve in declared.lane_serves:
            (home / lane_serve.work_directory).mkdir(parents=True, exist_ok=True)
        plists = self._plists(request, declared, texts)
        changed, held, out = False, [], ""
        for _role, entry in self._launchd_units(declared):
            label = self._label(entry)
            (home / entry.log_directory).mkdir(parents=True, exist_ok=True)
            destination = agents / f"{label}.plist"
            wanted = plists[f"{label}.plist"].encode()
            pid = self._serve_pid(label)
            rewritten = not destination.is_file() or destination.read_bytes() != wanted
            if rewritten and pid and self._children(pid):
                held.append(label)
                out += f"held: {label} runs lab work units and its property list differs; install again when idle\n"
                continue
            if rewritten:
                destination.write_bytes(wanted)
                destination.chmod(0o644)
            if rewritten and pid is not None:
                self._checked(["launchctl", "bootout", f"{self._domain()}/{label}"])
                self._await_unloaded(label)
            if rewritten or pid is None:
                self._checked(
                    ["launchctl", "bootstrap", self._domain(), str(destination)]
                )
                out += f"bootstrapped {label}\n"
                changed = True
            elif pid and self._launchd_behind_clone(request, pid):
                if self._children(pid):
                    held.append(label)
                    out = (
                        f"held: {label} runs lab work units and started before its clone's HEAD; install again when idle\n"
                        + out
                    )
                else:
                    self._checked(
                        ["launchctl", "kickstart", "-k", f"{self._domain()}/{label}"]
                    )
                    out += f"restarted {label} (started before its clone's HEAD)\n"
                    changed = True
        if not changed and not held:
            out = "no change\n" + out
        return ModelServeUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="success",
            reason="serve-restart-held" if held else "",
            stdout=out,
            changed=changed or linked,
            environments=plists,
            worktree_root=worktrees.state(dry_run=False),
        )

    def _launchd_status_or_uninstall(
        self, request: ModelServeUnitsRequest, declared: ModelServeUnitsOverlay
    ) -> ModelServeUnitsResult:
        home = Path(request.home)
        agents = home / str(self._unit["launchd"]["agents_directory"])
        code, out = 0, ""
        for _role, entry in self._launchd_units(declared):
            label = self._label(entry)
            if request.mode == "uninstall":
                self._run(["launchctl", "bootout", f"{self._domain()}/{label}"])
                (agents / f"{label}.plist").unlink(missing_ok=True)
                continue
            done = self._run(["launchctl", "print", f"{self._domain()}/{label}"])
            out += done.stdout or ""
            code = done.returncode or code
            log = home / entry.log_directory / "serve.log"
            if log.is_file():
                out += _tail(log, LOG_TAIL_LINES)
        return ModelServeUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="success" if not code else "failure",
            exit_code=code,
            stdout=out,
            changed=request.mode == "uninstall",
        )

    # -- status and uninstall -----------------------------------------------------------------

    def _status(
        self, request: ModelServeUnitsRequest, declared: ModelServeUnitsOverlay
    ) -> ModelServeUnitsResult:
        home = Path(request.home)
        code, out = 0, ""
        for _role, entry in self._declared_units(declared):
            done = self._run(
                ["systemctl", "--user", "status", entry.name, "--no-pager"]
            )
            out += done.stdout or ""
            code = done.returncode or code
            for drop_in, root in self._stale_drop_ins(request, entry):
                out += f"lane-worktree drop-in: {drop_in} (takes code from {root})\n"
            log = home / entry.log_directory / "serve.log"
            if log.is_file():
                out += _tail(log, LOG_TAIL_LINES)
        return ModelServeUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="success" if not code else "failure",
            exit_code=code,
            stdout=out,
        )

    def _uninstall(
        self, request: ModelServeUnitsRequest, declared: ModelServeUnitsOverlay
    ) -> ModelServeUnitsResult:
        unit = self._unit
        home = Path(request.home)
        for _role, entry in self._declared_units(declared):
            self._run(["systemctl", "--user", "disable", "--now", entry.name])
        for _role, entry in self._declared_units(declared):
            (home / str(unit["unit_directory"]) / entry.name).unlink(missing_ok=True)
            (home / entry.env_file).unlink(missing_ok=True)
        self._checked(["systemctl", "--user", "daemon-reload"])
        return ModelServeUnitsResult(
            unit=request.unit, mode=request.mode, status="success", changed=True
        )
