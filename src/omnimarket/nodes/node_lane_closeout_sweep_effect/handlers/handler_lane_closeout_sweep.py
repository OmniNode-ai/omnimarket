# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Close out every ended lane on this host, whichever launcher started it (OMN-23375).

A lane's trees and run directory live on the host it ran on, so the host closes them out. A lane has
ended when its context directory holds an end marker older than the grace, when a context directory with
no marker and no live process is older than the orphan age, or when a lane directory has no context
directory at all and is older than the orphan age. Each ended lane's trees go through the lane closeout
handler (unpushed commits to a WIP branch, uncommitted changes to a salvage branch, then removal); the run
directory goes once every tree is gone; one record per lane run says what became of it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.models.lane_closeout.enum_lane_guard_verdict import (
    EnumLaneGuardVerdict,
)
from omnimarket.models.lane_closeout.model_lane_closeout_record import (
    ModelLaneCloseoutRecord,
)
from omnimarket.models.lane_closeout.model_lane_closeout_request import (
    ModelLaneCloseoutRequest,
)
from omnimarket.models.lane_closeout.model_lane_closeout_sweep_request import (
    ModelLaneCloseoutSweepRequest,
)
from omnimarket.models.lane_closeout.model_lane_closeout_sweep_result import (
    ModelLaneCloseoutSweepResult,
)
from omnimarket.models.lane_closeout.model_lane_closeout_sweep_settings import (
    ModelLaneCloseoutSweepSettings,
)
from omnimarket.models.lane_closeout.model_lane_closeout_tree_outcome import (
    ModelLaneCloseoutTreeOutcome,
)
from omnimarket.models.lane_closeout.model_lane_guard_end_record import (
    ModelLaneGuardEndRecord,
)
from omnimarket.models.lane_closeout.model_lane_tree_inventory_request import (
    ModelLaneTreeInventoryRequest,
)
from omnimarket.nodes.node_lane_closeout_effect.handlers.handler_lane_closeout import (
    HandlerLaneCloseout,
)
from omnimarket.nodes.node_lane_tree_inventory_effect.handlers.handler_lane_tree_inventory import (
    HandlerLaneTreeInventory,
)

RECEIPT_RUNNING = ("placing", "preparing", "running")
RECEIPT_RUNNER_MARKER = "onex_remote_lane"
RECEIPT_LOST_STATUS = "runner-lost"
RECEIPT_LOST_EXIT = 70
_RECEIPT_SKIP = (".job.json", ".finished.json")
_RUN_HASH = re.compile(r"-[0-9a-f]{6}$")
# The guard names its unit onexlane-<lane>-<run tail> and its end record file after the unit.
GUARD_UNIT_PREFIX = "onexlane-"
_GUARD_NAME_CHARS = re.compile(r"[^A-Za-z0-9_.-]")


@dataclass(frozen=True)
class _Ended:
    lane: str
    run: str
    ended_by: str
    context: Path | None
    workdir: Path | None
    root: Path | None = None


def parse_lsof_cwds(output: str) -> list[str]:
    """The working directories named by ``lsof -a -d cwd -Fn`` output (the ``n`` lines)."""
    return [line[1:] for line in output.splitlines() if line.startswith("n")]


def _lsof_cwds(timeout_s: float = 30.0) -> list[str] | None:
    """Working directories read with lsof, for a host with no /proc (macOS); None when lsof cannot say."""
    try:
        done = subprocess.run(
            ["lsof", "-a", "-d", "cwd", "-Fn"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    # lsof exits 1 when some process was unreadable; the lines it did print still count
    if done.returncode not in (0, 1) or not done.stdout:
        return None
    return parse_lsof_cwds(done.stdout)


def process_cwds() -> list[str] | None:
    """The working directory of every process this user can read; None when the host cannot say."""
    proc = Path("/proc")
    if not proc.is_dir():
        return _lsof_cwds()
    found: list[str] = []
    for entry in proc.iterdir():
        if entry.name.isdigit():
            try:
                found.append(os.readlink(entry / "cwd"))
            except OSError:
                continue
    return found


def process_command(pid: int) -> str | None:
    """The command line of a process, or None when no such process can be read."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        raw = b""
    if raw:
        return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
    try:
        done = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def _pid_alive(pid_file: Path) -> bool:
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return True


def _inside(cwds: list[str], *paths: Path | None) -> bool:
    # /proc/<pid>/cwd names the resolved path; a runs root reached through a symlink (~/lab-run ->
    # /data/lab-run on two lab hosts) never matched it, and live lanes were closed out (OMN-23404).
    resolved = [os.path.realpath(cwd) for cwd in cwds]
    for path in paths:
        if path is None:
            continue
        for prefix in {str(path), os.path.realpath(path)}:
            if any(
                cwd == prefix or cwd.startswith(prefix + "/")
                for cwd in (*cwds, *resolved)
            ):
                return True
    return False


def _newest(*paths: Path) -> float:
    times = []
    for path in paths:
        try:
            times.append(path.stat().st_mtime)
        except OSError:
            continue
    return max(times) if times else 0.0


def _remove_tree(path: Path, root: Path) -> bool:
    """Remove a directory directly under ``root``; a symlink or any other location is never touched."""
    if path.is_symlink() or path.parent != root:
        return not path.exists()
    shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


def _runs_roots(settings: ModelLaneCloseoutSweepSettings) -> tuple[Path, ...]:
    """The run roots to scan: ``runs_root`` first, then each ``extra_runs_roots`` entry, each once."""
    roots: list[Path] = []
    for raw in (settings.runs_root, *settings.extra_runs_roots):
        root = Path(raw).expanduser()
        if root not in roots:
            roots.append(root)
    return tuple(roots)


class HandlerLaneCloseoutSweep:
    """Find the ended lanes of this host and close each one out."""

    def __init__(
        self,
        live_cwds: Callable[[], list[str] | None] = process_cwds,
        clock: Callable[[], float] = time.monotonic,
        runner_command: Callable[[int], str | None] = process_command,
    ) -> None:
        self._live_cwds = live_cwds
        self._runner_command = runner_command
        self._clock = clock
        self._inventory = HandlerLaneTreeInventory()
        self._closeout = HandlerLaneCloseout()

    def handle(
        self, request: ModelLaneCloseoutSweepRequest
    ) -> ModelLaneCloseoutSweepResult:
        registry_root = Path(request.registry_root)
        state_dir = Path(request.state_dir)
        if not registry_root.is_absolute() or not state_dir.is_absolute():
            raise ValueError(
                f"Expected absolute paths for the registry root and state directory: "
                f"{request.registry_root}, {request.state_dir}"
            )
        settings = request.settings
        runs_roots = _runs_roots(settings)
        worktrees = registry_root / settings.worktrees_dir
        records = state_dir / settings.records_dir

        started = self._clock()
        ended, running = self._discover(request, runs_roots, worktrees)
        pending = [e for e in ended if not self._complete(records, e.run)]
        live = self._live_cwds()
        closed: list[ModelLaneCloseoutRecord] = []
        skipped_live: list[str] = []
        if not request.read_only:
            for item in pending[: settings.max_lanes_per_sweep]:
                if self._clock() - started >= settings.tick_budget_seconds:
                    break  # the unit's run limit is near: the rest wait for the next tick
                lane_dir = worktrees / item.lane
                if live is None or _inside(live, lane_dir, item.context, item.workdir):
                    skipped_live.append(item.lane)
                    continue
                if item.lane in running:
                    continue
                record = self._close(request, item, lane_dir)
                self._write_record(records, record)
                closed.append(record)

        unrecorded = tuple(e.lane for e in ended if not self._recorded(records, e.run))
        receipts_lost = self._reap_receipts(request)
        return ModelLaneCloseoutSweepResult(
            correlation_id=request.correlation_id,
            host=request.host,
            ended_lanes=len(ended),
            unrecorded=len(unrecorded),
            unrecorded_lanes=unrecorded,
            closed=tuple(closed),
            skipped_running=tuple(sorted(running)),
            skipped_live=tuple(skipped_live),
            receipts_lost=receipts_lost,
            read_only=request.read_only,
        )

    # -- receipts ----------------------------------------------------------------

    def _reap_receipts(self, request: ModelLaneCloseoutSweepRequest) -> tuple[str, ...]:
        """End every remote-lane receipt whose runner is gone; a read-only sweep only names them.

        A receipt is lost when it is not final, is placing, preparing or running, names an integer pid, started
        over ``receipt_min_age_seconds`` ago, and its pid is not a process whose command line names
        ``onex_remote_lane`` and the lane. Only the runner's own finish() ends a receipt otherwise, and a crash
        or kill never reaches it.
        """
        root = Path(request.settings.receipts_root).expanduser()
        if not root.is_dir():
            return ()
        memo_path = Path(request.state_dir) / "receipts-final.txt"
        remembered: set[str] = set()
        try:
            remembered = {
                line.strip()
                for line in memo_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            }
        except OSError:
            remembered = set()
        initial_remembered = set(remembered)
        seen: set[str] = set()
        newly = 0
        lost: list[str] = []
        for path in sorted(root.glob("*/rlane-*.json")) + sorted(
            root.glob("rlane-*.json")
        ):
            if path.name.endswith(_RECEIPT_SKIP) or path.is_symlink():
                continue
            relative = path.relative_to(root).as_posix()
            seen.add(relative)
            if relative in remembered:
                continue
            try:
                body = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(body, dict) and body.get("final") is True:
                remembered.add(relative)
                newly += 1
                if not request.read_only and newly % 500 == 0:
                    self._write_receipt_memo(memo_path, remembered)
                continue
            if not self._receipt_lost(request, body):
                continue
            lost.append(str(body.get("run_id") or path.stem))
            if not request.read_only:
                self._end_receipt(path, body)
        if not request.read_only:
            kept = remembered & seen
            if newly or kept != initial_remembered:
                self._write_receipt_memo(memo_path, kept)
        return tuple(lost)

    @staticmethod
    def _write_receipt_memo(memo_path: Path, entries: set[str]) -> None:
        try:
            memo_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = memo_path.with_name(memo_path.name + ".tmp")
            tmp_path.write_text(
                "".join(f"{entry}\n" for entry in sorted(entries)), encoding="utf-8"
            )
            tmp_path.replace(memo_path)
        except OSError:
            pass

    def _receipt_lost(
        self, request: ModelLaneCloseoutSweepRequest, body: object
    ) -> bool:
        if not isinstance(body, dict) or body.get("final") is not False:
            return False
        pid = body.get("pid")
        if body.get("status") not in RECEIPT_RUNNING or type(pid) is not int or pid < 1:
            return False
        try:
            started = datetime.strptime(
                str(body.get("started_at")), "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=UTC)
        except ValueError:
            return False
        if (
            request.now - started.timestamp()
            <= request.settings.receipt_min_age_seconds
        ):
            return False
        command = self._runner_command(pid) or ""
        lane = str(body.get("lane") or "")
        return not (RECEIPT_RUNNER_MARKER in command and lane and lane in command)

    def _end_receipt(self, path: Path, body: dict[str, object]) -> None:
        ended = _newest(
            path,
            path.with_suffix(".log.jsonl"),
            path.with_suffix(".out"),
        )
        body.update(
            {
                "status": RECEIPT_LOST_STATUS,
                "final": True,
                "exit_code": RECEIPT_LOST_EXIT,
                "ended_at": datetime.fromtimestamp(ended, UTC).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                "error": f"runner pid {body['pid']} is not a live {RECEIPT_RUNNER_MARKER} process for lane {body.get('lane')}",
            }
        )
        held = path.with_suffix(".json.tmp")
        held.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
        held.replace(path)

    # -- reading -----------------------------------------------------------------

    def _lane_of(self, request: ModelLaneCloseoutSweepRequest, run: str) -> str:
        lane = run
        for prefix in request.settings.run_prefixes:
            if lane.startswith(prefix):
                lane = lane[len(prefix) :]
                break
        return _RUN_HASH.sub("", lane)

    def _discover(
        self,
        request: ModelLaneCloseoutSweepRequest,
        runs_roots: tuple[Path, ...],
        worktrees: Path,
    ) -> tuple[list[_Ended], set[str]]:
        settings = request.settings
        now = request.now
        ended: list[_Ended] = []
        running: set[str] = set()
        known: set[str] = set()
        suffix = settings.ctx_suffix
        contexts = [
            (runs_root, context)
            for runs_root in runs_roots
            if runs_root.is_dir()
            for context in sorted(
                p
                for p in runs_root.iterdir()
                if p.is_dir() and not p.is_symlink() and p.name.endswith(suffix)
            )
        ]
        for runs_root, context in contexts:
            run = context.name[: -len(suffix)]
            lane = self._lane_of(request, run)
            known.add(lane)
            if request.lane is not None and lane != request.lane:
                continue
            workdir = runs_root / run
            marker = next(
                (m for m in settings.finished_markers if (context / m).is_file()), None
            )
            if marker is not None:
                ended_at = (context / marker).stat().st_mtime
                if now - ended_at < settings.grace_seconds:
                    continue
                ended.append(_Ended(lane, run, marker, context, workdir, runs_root))
                continue
            last = _newest(context, context / "run.out", context / "run.pid")
            if now - last >= settings.orphan_age_seconds and not _pid_alive(
                context / "run.pid"
            ):
                ended.append(
                    _Ended(lane, run, "orphan-age", context, workdir, runs_root)
                )
            else:
                running.add(lane)
        if worktrees.is_dir():
            for lane_dir in sorted(p for p in worktrees.iterdir() if p.is_dir()):
                lane = lane_dir.name
                if lane in known or (request.lane is not None and lane != request.lane):
                    continue
                children = [c for c in lane_dir.iterdir() if c.is_dir()]
                if now - _newest(lane_dir, *children) >= settings.orphan_age_seconds:
                    ended.append(_Ended(lane, lane, "orphan-lane-dir", None, None))
        return ended, running

    def _complete(self, records: Path, run: str) -> bool:
        path = records / f"{run}.json"
        try:
            return bool(json.loads(path.read_text(encoding="utf-8")).get("complete"))
        except (OSError, ValueError):
            return False

    def _recorded(self, records: Path, run: str) -> bool:
        return (records / f"{run}.json").is_file()

    def _end_record(
        self, settings: ModelLaneCloseoutSweepSettings, lane: str
    ) -> tuple[ModelLaneGuardEndRecord | None, str]:
        """The lane guard's end record of a killed lane (newest file of its unit first); the error names the file,
        never its content. The guard names the file ``<unit prefix><lane>-<run tail>.json``."""
        if not settings.end_records_dir:
            return None, ""
        directory = Path(settings.end_records_dir)
        if not directory.is_dir():
            return None, ""
        prefix = (
            f"{GUARD_UNIT_PREFIX}{_GUARD_NAME_CHARS.sub('-', lane)[:60].strip('-.')}-"
        )
        files = [
            p
            for p in directory.iterdir()
            if p.name.startswith(prefix)
            and p.name.endswith(".json")
            and p.is_file()
            and not p.is_symlink()
        ]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        unreadable = ""
        for path in files:
            try:
                record = ModelLaneGuardEndRecord.model_validate_json(
                    path.read_text(encoding="utf-8")
                )
            except ValueError as exc:
                unreadable = unreadable or f"{type(exc).__name__} in {path.name}"
                continue
            except OSError:
                unreadable = unreadable or f"OSError in {path.name}"
                continue
            if record.lane == lane:
                return record, ""
        return None, unreadable

    @staticmethod
    def _unpushed_paths(record: ModelLaneGuardEndRecord | None) -> set[str]:
        """The trees the end record says hold unpushed commits, changed files, or could not be read."""
        if record is None:
            return set()
        return {
            Path(t.path).resolve().as_posix()
            for t in record.trees
            if t.unpushed_commits > 0 or t.changed_files > 0 or not t.readable
        }

    # -- closing -----------------------------------------------------------------

    def _close(
        self,
        request: ModelLaneCloseoutSweepRequest,
        item: _Ended,
        lane_dir: Path,
    ) -> ModelLaneCloseoutRecord:
        prefix = request.settings.salvage_branch_prefix
        outcomes: list[ModelLaneCloseoutTreeOutcome] = []
        error = ""
        run_dir_removed = False
        end_record, end_record_error = self._end_record(request.settings, item.lane)
        unpushed = self._unpushed_paths(end_record)
        try:
            trees = (
                self._inventory.handle(
                    ModelLaneTreeInventoryRequest(lane_dir=str(lane_dir))
                ).trees
                if lane_dir.is_dir()
                else ()
            )
            for line in trees:
                relative = Path(line.path).relative_to(lane_dir).as_posix()
                tag = re.sub(
                    r"[^A-Za-z0-9._-]+", "-", f"{item.lane}-{item.run}-{relative}"
                ).strip("-.")
                guarded = Path(line.path).resolve().as_posix() in unpushed
                closeout = ModelLaneCloseoutRequest(
                    correlation_id=request.correlation_id,
                    lane=item.lane,
                    tree=line.path,
                    tag=tag,
                    salvage_branch=f"{prefix}/{tag}",
                    remove=not guarded,
                )
                result = self._closeout.handle(closeout)
                if guarded:
                    # A tree the end record says holds unpushed work is removed only once that work is pushed.
                    if result.verdict is EnumLaneGuardVerdict.WIP and result.wip_push:
                        result = self._closeout.handle(
                            closeout.model_copy(update={"remove": True})
                        )
                    elif result.verdict is EnumLaneGuardVerdict.OK:
                        result = result.model_copy(
                            update={
                                "cell": f"worktree=kept:{line.path}:end-record-unpushed-work"
                            }
                        )
                outcomes.append(
                    ModelLaneCloseoutTreeOutcome(
                        tree=result.tree,
                        verdict=result.verdict,
                        pushed_branch=result.wip_push,
                        removed=result.removed,
                        cell=result.cell,
                    )
                )
            if all(o.removed for o in outcomes):
                if lane_dir.is_dir():
                    shutil.rmtree(lane_dir, ignore_errors=True)
                run_dir_removed = True
                for path in (item.workdir, item.context):
                    if path is not None and path.exists():
                        run_dir_removed = (
                            item.root is not None
                            and _remove_tree(path, item.root)
                            and run_dir_removed
                        )
        except (
            Exception
        ) as exc:  # one lane's failure is its record, not the sweep's end
            error = f"{type(exc).__name__}: {exc}"[:300]
        return ModelLaneCloseoutRecord(
            lane=item.lane,
            run=item.run,
            host=request.host,
            closed_at=datetime.fromtimestamp(request.now, UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            ended_by=item.ended_by,
            trees=tuple(outcomes),
            end_record=end_record,
            end_record_error=end_record_error,
            run_dir_removed=run_dir_removed,
            complete=not error and run_dir_removed and not lane_dir.exists(),
            error=error,
        )

    def _write_record(self, records: Path, record: ModelLaneCloseoutRecord) -> None:
        records.mkdir(parents=True, exist_ok=True)
        path = records / f"{record.run}.json"
        held = path.with_suffix(".json.tmp")
        held.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
        held.replace(path)
