# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Conservative host hygiene using a deployment census.

Sweep stale temporary entries owned by this user only when no process holds them.
Preserve session entries, declared lane containers, running containers and compose
projects with running containers. Prune unused images and cap the build cache;
prune anonymous volumes only on engines that support anonymous-only pruning.
Remove a dedicated builder whose record is gone once nothing uses it; keep its state volume.
An unreadable census preserves every container while the prunes still run.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
)
from omnimarket.protocols.protocol_docker_engine import ProtocolDockerEngine

from ..models.model_lab_disk_hygiene_deployment import ModelLabDiskHygieneDeployment
from ..models.model_lab_disk_hygiene_request import ModelLabDiskHygieneRequest
from ..models.model_lab_disk_hygiene_result import (
    ModelLabDiskHygieneKeptVolume,
    ModelLabDiskHygieneResult,
    ModelLabDiskHygieneStep,
)

OVERLAY_ENV = "OMNIMARKET_LAB_DISK_HYGIENE_OVERLAY"
BUILDER_CACHE_KEY = "dedicated_builder_cache_max_gb"
IMAGE_STORE_KEY = "cluster_image_store_max_gb"
# The cluster's own tool. Its store belongs to root, as the store of every k3s node does.
CLUSTER_IMAGES = ("sudo", "-n", "k3s", "crictl")
# buildx names a builder's container `buildx_buildkit_<builder><node number>`.
BUILDER_CONTAINER_PREFIX = "buildx_buildkit_"


class LabDiskHygieneConfigurationError(ValueError):
    """Missing or invalid deployment configuration."""


def load_deployment_overlay() -> ModelLabDiskHygieneDeployment | None:
    """Read the explicit pointer, otherwise the first existing overlay in root order."""
    if OVERLAY_ENV in os.environ:
        pointer = os.environ[OVERLAY_ENV]
        if not pointer:
            raise LabDiskHygieneConfigurationError(
                f"{OVERLAY_ENV}: empty overlay pointer"
            )
        path = Path(pointer)
        source = OVERLAY_ENV
    else:
        path = None
        source = "ONEX_SKILL_OVERLAY_ROOTS"
        for root in os.environ.get(source, "").split(os.pathsep):
            if not root:
                continue
            candidate = Path(root) / "node_lab_disk_hygiene_effect" / "overlay.yaml"
            if candidate.exists():
                path = candidate
                break
    if path is None:
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("overlay must be a mapping")
        optional = {BUILDER_CACHE_KEY, IMAGE_STORE_KEY}
        if not {"census_path"} <= set(raw) <= {"census_path", *optional}:
            raise ValueError(
                f"overlay must contain census_path and may contain {', '.join(sorted(optional))}"
            )
        return ModelLabDiskHygieneDeployment(
            census_path=raw["census_path"],
            dedicated_builder_cache_max_gb=raw.get(BUILDER_CACHE_KEY),
            cluster_image_store_max_gb=raw.get(IMAGE_STORE_KEY),
        )
    except (OSError, UnicodeError, yaml.YAMLError, ValueError, TypeError) as exc:
        raise LabDiskHygieneConfigurationError(
            f"{source}: invalid deployment overlay ({type(exc).__name__})"
        ) from None


STOPPED_STATES = frozenset({"exited", "created", "dead"})
PS_FORMAT = '{{.ID}}\t{{.Names}}\t{{.State}}\t{{.Label "com.docker.compose.project"}}'
INSPECT_FORMAT = "{{.Id}}\t{{.State.FinishedAt}}"
DOCKER_TIMEOUT_S = 1800
# Session and service entries that live in a temp dir for as long as their owner does.
TMP_RESERVED = (
    "tmux-*",
    "ssh-*",
    ".X*",
    ".ICE-unix",
    ".font-unix",
    "pulse-*",
    "systemd-private-*",
    "snap-private-tmp",
    "*.sock",
    "*.pid",
    "*.lock",
)
# Docker 23 made `docker volume prune` anonymous-only; before it, unused named volumes went too.
ANONYMOUS_ONLY_VOLUME_PRUNE_MAJOR = 23

Runner = Callable[..., subprocess.CompletedProcess[str]]


def _subprocess_run(argv: Sequence[str], **kw: Any) -> subprocess.CompletedProcess[str]:
    timeout = int(kw.get("timeout", DOCKER_TIMEOUT_S))
    try:
        return subprocess.run(
            list(argv), capture_output=True, text=True, check=False, timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(list(argv), 124, "", f"timed out: {exc}")
    except OSError as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def declared_lane_objects(census: Path) -> tuple[set[str], set[str]]:
    """(compose projects, container names) every declared lane owns, on any host."""
    try:
        data = yaml.safe_load(census.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"{census}: {exc}") from exc
    lanes = data.get("lanes") if isinstance(data, dict) else None
    if not isinstance(lanes, dict):
        raise ValueError(f"{census}: no lanes mapping")
    projects: set[str] = set()
    names: set[str] = set()
    for lane in lanes.values():
        if not isinstance(lane, dict):
            continue
        project = lane.get("compose_project")
        if isinstance(project, str) and project:
            projects.add(project)
        for value in lane.values():
            if not isinstance(value, list):
                continue
            for item in value:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    names.add(item["name"])
    return projects, names


def _tail(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


def _finished_at(raw: str) -> datetime | None:
    """A Docker RFC 3339 time with nanoseconds, or None for the zero time or garbage."""
    text = raw.strip()
    if not text or text.startswith("0001-01-01"):
        return None
    text = text.replace("Z", "+00:00")
    if "." in text:
        head, rest = text.split(".", 1)
        count = len(rest) - len(rest.lstrip("0123456789"))
        digits, zone = rest[:count], rest[count:]
        text = f"{head}.{digits[:6]}{zone}"
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _lane_named(name: str, declared: set[str], names: set[str]) -> bool:
    """The census names the container, or it carries a declared project's name prefix."""
    return name in names or any(name.startswith(f"{project}-") for project in declared)


def mapped_paths(maps: str) -> set[str]:
    """The file paths of a /proc/<pid>/maps text. An anonymous mapping has five fields and
    padding spaces after the fifth, so a line is split, never indexed by its space count."""
    paths: set[str] = set()
    for line in maps.splitlines():
        fields = line.split(None, 5)
        if len(fields) == 6 and fields[5].startswith("/"):
            paths.add(fields[5])
    return paths


def _held_paths() -> set[str] | None:
    """Every path a readable process works in, holds open or maps; None without /proc."""
    proc = Path("/proc")
    if not (proc / "self").is_dir():
        return None
    held: set[str] = set()
    for pid in proc.iterdir():
        if not pid.name.isdigit():
            continue
        for link in (pid / "cwd", pid / "root"):
            with contextlib.suppress(OSError):
                held.add(os.readlink(link))
        try:
            fds = list((pid / "fd").iterdir())
        except OSError:
            fds = []
        for fd in fds:
            with contextlib.suppress(OSError):
                held.add(os.readlink(fd))
        try:
            maps = (pid / "maps").read_text(encoding="utf-8", errors="replace")
        except OSError:
            maps = ""
        held.update(mapped_paths(maps))
    return held


def _stale_tmp_entry(entry: Path, cutoff: float, held: set[str]) -> bool:
    """True for an entry this user owns, of no reserved name, untouched since cutoff, unheld."""
    name = entry.name
    if any(fnmatch.fnmatch(name, pattern) for pattern in TMP_RESERVED):
        return False
    try:
        st = entry.lstat()
    except OSError:
        return False
    if st.st_uid != os.getuid() or entry.is_symlink():
        return False
    prefix = str(entry)
    if any(path == prefix or path.startswith(prefix + "/") for path in held):
        return False
    if st.st_mtime >= cutoff:
        return False
    if entry.is_dir():
        for dirpath, dirnames, filenames in os.walk(entry):
            for child in [*dirnames, *filenames]:
                try:
                    if os.lstat(os.path.join(dirpath, child)).st_mtime >= cutoff:
                        return False
                except OSError:
                    return False
    return True


def _tree_bytes(entry: Path) -> int:
    if not entry.is_dir() or entry.is_symlink():
        try:
            return entry.lstat().st_size
        except OSError:
            return 0
    total = 0
    for dirpath, _, filenames in os.walk(entry):
        for name in filenames:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(dirpath, name)).st_size
    return total


def _freed(detail: str) -> str:
    """The space a prune's last line says it gave back; empty when it names none."""
    for label in ("Total reclaimed space:", "Total:"):
        if detail.startswith(label):
            return detail.removeprefix(label).strip()
    return ""


def _builder_facts(text: str) -> tuple[datetime | None, bool, str] | None:
    """(created, a client is connected, state volume) from ``BUILDER_FACTS_FORMAT``; None when the text is not that."""
    fields = text.rstrip("\n").split("\t")
    # The engine node strips its output, which drops the tab before an empty volume name.
    if len(fields) == 2:
        fields.append("")
    if len(fields) != 3:
        return None
    try:
        sessions = json.loads(fields[1])
    except ValueError:
        return None
    if sessions is not None and not isinstance(sessions, list):
        return None
    return _finished_at(fields[0]), bool(sessions), fields[2]


def _leftover_limits() -> dict[str, Any]:
    """The contract's ``builder_leftover`` section."""
    contract = resources.files("omnimarket.nodes.node_lab_disk_hygiene_effect")
    text = (contract / "contract.yaml").read_text(encoding="utf-8")
    section: dict[str, Any] = yaml.safe_load(text)["builder_leftover"]
    return section


def _with_line(result: ModelLabDiskHygieneResult) -> ModelLabDiskHygieneResult:
    """The result with the one line its unit records."""
    parts = [
        f"docker={result.docker}",
        f"docker_freed={result.freed_bytes / 1e9:.1f}GB",
        f"containers_removed={len(result.removed_containers)}",
        f"tmp_removed={len(result.removed_tmp)}",
    ]
    if result.ghost_containers:
        parts.append(f"ghost_containers={len(result.ghost_containers)}")
    if result.removed_builders:
        parts.append(f"builders_removed={len(result.removed_builders)}")
    if result.kept_builders:
        parts.append(f"builders_kept={len(result.kept_builders)}")
    if result.kept_volumes:
        listed = ",".join(f"{v.volume}:{v.size}" for v in result.kept_volumes)
        parts.append(f"volumes_kept={listed}")
    freed = ",".join(f"{s.step}:{s.freed}" for s in result.steps if s.freed)
    if freed:
        parts.append(f"freed={freed}")
    if result.errors:
        parts.append(f"docker_errors={len(result.errors)}")
    return replace(result, line=" ".join(parts))


def _image_store_gb(text: str) -> float | None:
    """The size of the cluster's image store in GB from ``crictl imagefsinfo``; None when the text names none."""
    try:
        status = json.loads(text)["status"]
        stores = status.get("imageFilesystems") or [status]
        return sum(int(store["usedBytes"]["value"]) for store in stores) / 1e9
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _major(version: str) -> int:
    head = version.strip().split(".", 1)[0]
    return int(head) if head.isdigit() else 0


class HandlerLabDiskHygiene:
    """Run one Docker hygiene pass and report what it removed and freed."""

    def __init__(
        self,
        engine: ProtocolDockerEngine,
        run: Runner | None = None,
        disk_free: Callable[[Path], int] | None = None,
        which: Callable[[str], str | None] | None = None,
        now: Callable[[], datetime] | None = None,
        held_paths: Callable[[], set[str] | None] | None = None,
        overlay: ModelLabDiskHygieneDeployment | None = None,
    ) -> None:
        self._overlay = overlay
        self._run: Runner = run or _subprocess_run
        self._disk_free = disk_free or _free_bytes
        self._which = which or shutil.which
        self._now = now or (lambda: datetime.now(UTC))
        self._held_paths = held_paths or _held_paths
        self._engine = engine

    def handle(self, request: ModelLabDiskHygieneRequest) -> ModelLabDiskHygieneResult:
        return _with_line(self._pass(request))

    def _pass(self, request: ModelLabDiskHygieneRequest) -> ModelLabDiskHygieneResult:
        census = request.census
        builder_cap = request.dedicated_builder_cache_max_gb
        store_cap = request.cluster_image_store_max_gb
        if census is None:
            deployment = self._overlay or load_deployment_overlay()
            if deployment is not None:
                census = request.omni_home / deployment.census_path
                builder_cap = deployment.dedicated_builder_cache_max_gb or builder_cap
                store_cap = deployment.cluster_image_store_max_gb or store_cap
        before = self._disk_free(request.omni_home)
        errors: list[str] = []
        tmp_removed, tmp_bytes = self._stale_tmp(request, errors)
        if self._which("docker") is None:
            return ModelLabDiskHygieneResult(
                docker="absent",
                free_bytes_before=before,
                free_bytes_after=self._disk_free(request.omni_home),
                removed_tmp=tuple(tmp_removed),
                removed_tmp_bytes=tmp_bytes,
                errors=tuple(errors),
            )
        version = self._run(["docker", "version", "--format", "{{.Server.Version}}"])
        if version.returncode != 0:
            errors.append(
                f"docker version exit {version.returncode}: {_tail(version.stderr)}"
            )
            return ModelLabDiskHygieneResult(
                docker="unreachable",
                free_bytes_before=before,
                free_bytes_after=self._disk_free(request.omni_home),
                removed_tmp=tuple(tmp_removed),
                removed_tmp_bytes=tmp_bytes,
                errors=tuple(errors),
            )
        steps: list[ModelLabDiskHygieneStep] = []
        census_ok = True
        try:
            if census is None:
                raise ValueError(
                    "census not configured: no request census and no overlay census_path; no container removed"
                )
            declared, names = declared_lane_objects(census)
        except ValueError as exc:
            census_ok, declared, names = False, set(), set()
            errors.append(
                str(exc)
                if census is None
                else f"census unreadable, no container removed: {exc}"[:400]
            )
        removed, kept, running, ghosts = self._containers(
            request, census_ok, declared, names, steps, errors
        )
        removed_builders: list[str] = []
        kept_builders: list[str] = []
        kept_volumes: list[ModelLabDiskHygieneKeptVolume] = []
        if not request.dry_run:
            self._prunes(request, _major(version.stdout), steps, errors)

            def declared_builder(container: str) -> bool:
                return not census_ok or _lane_named(container, declared, names)

            removed_builders, kept_builders = self._dedicated_builders(
                builder_cap,
                declared_builder,
                steps,
                errors,
                kept_volumes,
            )
            self._cluster_image_store(store_cap, steps, errors)
        return ModelLabDiskHygieneResult(
            docker="dry-run" if request.dry_run else "ran",
            free_bytes_before=before,
            free_bytes_after=self._disk_free(request.omni_home),
            protected_projects=tuple(sorted(declared | running)),
            removed_containers=tuple(removed),
            kept_containers=tuple(kept),
            ghost_containers=tuple(ghosts),
            removed_tmp=tuple(tmp_removed),
            removed_tmp_bytes=tmp_bytes,
            removed_builders=tuple(removed_builders),
            kept_builders=tuple(kept_builders),
            kept_volumes=tuple(kept_volumes),
            steps=tuple(steps),
            errors=tuple(errors),
        )

    def _stale_tmp(
        self, request: ModelLabDiskHygieneRequest, errors: list[str]
    ) -> tuple[list[str], int]:
        """Remove top-level temp entries this user owns that nothing touched or holds."""
        if not request.tmp_dirs:
            return [], 0
        held = self._held_paths()
        if held is None:
            errors.append(
                "stale tmp skipped: process working paths unreadable (no /proc)"
            )
            return [], 0
        cutoff = self._now().timestamp() - request.tmp_stale_hours * 3600
        removed: list[str] = []
        freed = 0
        for root in request.tmp_dirs:
            try:
                entries = sorted(root.iterdir())
            except OSError as exc:
                errors.append(f"stale tmp: {root}: {exc}"[:300])
                continue
            for entry in entries:
                if not _stale_tmp_entry(entry, cutoff, held):
                    continue
                size = _tree_bytes(entry)
                if not request.dry_run:
                    try:
                        if entry.is_dir() and not entry.is_symlink():
                            shutil.rmtree(entry)
                        else:
                            entry.unlink()
                    except OSError as exc:
                        errors.append(f"stale tmp: {entry}: {exc}"[:300])
                        continue
                removed.append(entry.name)
                freed += size
        return removed, freed

    def _step(
        self,
        name: str,
        argv: list[str],
        steps: list[ModelLabDiskHygieneStep],
        errors: list[str],
    ) -> subprocess.CompletedProcess[str]:
        proc = self._run(argv)
        self._record(name, argv, proc, steps, errors)
        return proc

    def _record(
        self,
        name: str,
        argv: list[str],
        proc: subprocess.CompletedProcess[str],
        steps: list[ModelLabDiskHygieneStep],
        errors: list[str],
        freed: str | None = None,
    ) -> None:
        detail = _tail(proc.stdout or proc.stderr)
        steps.append(
            ModelLabDiskHygieneStep(
                step=name,
                argv=tuple(argv),
                exit_code=proc.returncode,
                detail=detail,
                freed=_freed(detail) if freed is None else freed,
            )
        )
        if proc.returncode != 0:
            errors.append(f"{name} exit {proc.returncode}: {_tail(proc.stderr)}")

    def _containers(
        self,
        request: ModelLabDiskHygieneRequest,
        census_ok: bool,
        declared: set[str],
        names: set[str],
        steps: list[ModelLabDiskHygieneStep],
        errors: list[str],
    ) -> tuple[list[str], list[str], set[str], list[str]]:
        listed = self._run(["docker", "ps", "-a", "--no-trunc", "--format", PS_FORMAT])
        if listed.returncode != 0:
            errors.append(f"docker ps exit {listed.returncode}: {_tail(listed.stderr)}")
            return [], [], set(), []
        rows = [line.split("\t") for line in listed.stdout.splitlines() if line.strip()]
        rows = [[*r, "", "", "", ""][:4] for r in rows]
        running = {r[3] for r in rows if r[2] == "running" and r[3]}
        removed: list[str] = []
        kept: list[str] = []
        ghosts: list[str] = []
        candidates: dict[str, str] = {}
        for cid, name, state, project in rows:
            if state not in STOPPED_STATES:
                continue
            if (
                not census_ok
                or project in declared
                or project in running
                or _lane_named(name, declared, names)
            ):
                kept.append(name)
            else:
                candidates[cid] = name
        if not candidates:
            return removed, kept, running, ghosts
        ages = self._run(["docker", "inspect", "--format", INSPECT_FORMAT, *candidates])
        finished = {}
        for line in ages.stdout.splitlines():
            if not line.strip():
                continue
            cid, _, stamp = line.partition("\t")
            finished[cid.strip()] = _finished_at(stamp)
        every_unknown = all(
            f"no such object: {cid}" in ages.stderr.lower() for cid in candidates
        )
        if ages.returncode != 0 and not finished and not every_unknown:
            # No age read and the engine did not name every candidate as an unknown
            # object (a hung or absent engine): remove nothing. When it did name them
            # all, each one is a ghost and falls through to the ghost branch below.
            errors.append(
                f"docker inspect exit {ages.returncode}: {_tail(ages.stderr)}"
            )
            kept.extend(name or cid[:12] for cid, name in candidates.items())
            return removed, kept, running, ghosts
        bar = request.exited_container_hours * 3600
        doomed: list[str] = []
        for cid, name in candidates.items():
            if cid not in finished:
                kept.append(name or cid[:12])
                ghosts.append(cid[:12])
                continue
            when = finished.get(cid)
            if when is not None and (self._now() - when).total_seconds() < bar:
                kept.append(name)
            else:
                doomed.append(cid)
                removed.append(name)
        if doomed and not request.dry_run:
            self._step("containers", ["docker", "rm", *doomed], steps, errors)
        return removed, kept, running, ghosts

    def _dedicated_builders(
        self,
        cap_gb: float,
        protected: Callable[[str], bool],
        steps: list[ModelLabDiskHygieneStep],
        errors: list[str],
        kept_volumes: list[ModelLabDiskHygieneKeptVolume],
    ) -> tuple[list[str], list[str]]:
        """Hold each running dedicated image builder to the cap, and remove one without a record that nothing uses.

        Returns the builders without a record as (removed, kept).

        `docker builder prune` reaches the daemon's own builder only, and a dedicated one keeps the ceiling it was created
        with, so a lowered ceiling never reached it: 105 GB sat in an idle one on 2026-12-22 (OMN-28172).
        """
        listed = self._run(
            [
                "docker",
                "ps",
                "--filter",
                f"name={BUILDER_CONTAINER_PREFIX}",
                "--format",
                "{{.Names}}",
            ]
        )
        removed: list[str] = []
        kept: list[str] = []
        if listed.returncode != 0:
            errors.append(f"builders unread: {_tail(listed.stderr)}")
            return removed, kept
        nodes = [
            line.strip().removeprefix(BUILDER_CONTAINER_PREFIX)
            for line in listed.stdout.splitlines()
            if line.strip().startswith(BUILDER_CONTAINER_PREFIX)
        ]
        # The last digit is the node number; a builder of ten nodes does not exist here.
        for builder in sorted({n[:-1] for n in nodes if n[-1:].isdigit()} - {""}):
            argv = [
                "docker",
                "buildx",
                "prune",
                "--builder",
                builder,
                "-af",
                "--max-used-space",
                f"{cap_gb:g}gb",
            ]
            proc = self._run(argv)
            if proc.returncode != 0 and f'no builder "{builder}" found' in proc.stderr:
                containers = [
                    BUILDER_CONTAINER_PREFIX + n
                    for n in sorted(nodes)
                    if n[:-1] == builder and n[-1:].isdigit()
                ]
                gone = not any(map(protected, containers)) and self._leftover_builder(
                    builder, containers, steps, errors, kept_volumes
                )
                (removed if gone else kept).append(builder)
                continue
            self._record(f"builder_cache:{builder}", argv, proc, steps, errors)
        return removed, kept

    def _call_engine(
        self, engine: ProtocolDockerEngine, request: ModelDockerEngineRequest
    ) -> tuple[list[str], subprocess.CompletedProcess[str]]:
        """One call of the Docker engine node: (argv, what it said)."""
        result = engine.handle(request)
        argv = list(result.argv)
        return argv, subprocess.CompletedProcess(
            argv, result.code, result.output, result.detail
        )

    def _leftover_builder(
        self,
        builder: str,
        containers: list[str],
        steps: list[ModelLabDiskHygieneStep],
        errors: list[str],
        kept_volumes: list[ModelLabDiskHygieneKeptVolume],
    ) -> bool:
        """Remove a builder without a record, or keep it. True when every node of it is gone.

        A node's state volume is never removed: it is listed in ``kept_volumes`` once its container is gone.

        A job keeps the record of its builder in its own home, so a missing record alone does not show that the job
        ended: a connected client or a container younger than the bar keeps every node.
        """
        name = f"builder_leftover:{builder}"
        engine = self._engine
        limits = _leftover_limits()
        volumes: dict[str, str] = {}
        for container in containers:
            _, read = self._call_engine(
                engine,
                ModelDockerEngineRequest(
                    operation=EnumDockerEngineOperation.BUILDER_FACTS,
                    reference=container,
                    state_dir=limits["state_dir"],
                    timeout_s=DOCKER_TIMEOUT_S,
                ),
            )
            facts = _builder_facts(read.stdout) if read.returncode == 0 else None
            if facts is None:
                errors.append(f"{name}: {container} unread, kept: {_tail(read.stderr)}")
                return False
            created, in_use, volumes[container] = facts
            if (
                in_use
                or created is None
                or (self._now() - created).total_seconds()
                < limits["idle_age_hours"] * 3600
            ):
                return False
        for container, volume in volumes.items():
            # BuildKit's own record of its cache; walking the state directory did not end in 120 s on a lab host.
            _, used = self._call_engine(
                engine,
                ModelDockerEngineRequest(
                    operation=EnumDockerEngineOperation.BUILDER_CACHE_SIZE,
                    reference=container,
                    timeout_s=limits["size_read_timeout_seconds"],
                ),
            )
            size = _freed(_tail(used.stdout)) if used.returncode == 0 else ""
            argv, proc = self._call_engine(
                engine,
                ModelDockerEngineRequest(
                    operation=EnumDockerEngineOperation.REMOVE_CONTAINER,
                    reference=container,
                    timeout_s=DOCKER_TIMEOUT_S,
                ),
            )
            size = size or "size-unread"
            # With a state volume the cache stays on disk, so the removal gives none of it back.
            freed = size if proc.returncode == 0 and not volume else ""
            self._record(name, argv, proc, steps, errors, freed=freed)
            if proc.returncode != 0:
                return False
            if volume:
                kept_volumes.append(ModelLabDiskHygieneKeptVolume(volume, size))
        return True

    def _cluster_image_store(
        self,
        cap_gb: float,
        steps: list[ModelLabDiskHygieneStep],
        errors: list[str],
    ) -> None:
        """Remove the cluster's unused images once its store is over the cap (OMN-28184).

        The cluster's own cleanup starts when the volume is 85 percent full, the mark at which the host is already refused for
        work. ``rmi --prune`` leaves every image a container uses.
        """
        if self._which("k3s") is None:
            return
        read = self._run([*CLUSTER_IMAGES, "imagefsinfo"])
        used = _image_store_gb(read.stdout) if read.returncode == 0 else None
        steps.append(
            ModelLabDiskHygieneStep(
                step="cluster_image_store",
                argv=(*CLUSTER_IMAGES, "imagefsinfo"),
                exit_code=read.returncode,
                # A host whose cluster agent was taken out keeps the program: it answers with an error and has no store.
                detail="no store read" if used is None else f"{used:.1f} GB used",
            )
        )
        if used is not None and used > cap_gb:
            self._step(
                "cluster_images", [*CLUSTER_IMAGES, "rmi", "--prune"], steps, errors
            )

    def _prunes(
        self,
        request: ModelLabDiskHygieneRequest,
        major: int,
        steps: list[ModelLabDiskHygieneStep],
        errors: list[str],
    ) -> None:
        self._step(
            "images",
            [
                "docker",
                "image",
                "prune",
                "-af",
                "--filter",
                f"until={request.image_unused_hours}h",
            ],
            steps,
            errors,
        )
        cap = f"{request.build_cache_max_gb:g}gb"
        builder = ["docker", "builder", "prune", "-af"]
        proc = self._run([*builder, "--max-used-space", cap])
        if proc.returncode != 0 and "unknown flag" in proc.stderr:
            self._step("build_cache", [*builder, "--keep-storage", cap], steps, errors)
        else:
            self._record(
                "build_cache",
                [*builder, "--max-used-space", cap],
                proc,
                steps,
                errors,
            )
        if (
            request.prune_anonymous_volumes
            and major >= ANONYMOUS_ONLY_VOLUME_PRUNE_MAJOR
        ):
            self._step("volumes", ["docker", "volume", "prune", "-f"], steps, errors)
