# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabWorkProcessEffect -- run one unit's command, with its temp folder
and package environment in RAM when the host can give them (OMN-28167).

A run that has RAM gets one folder under ``<ram_root>/lab-work``, removed when
the run ends however it ends. That folder holds scratch only and may be emptied
at any moment: work trees, bare caches, logs and state stay under the work root
on the drive. A run over its share, one whose folder was emptied, or a host
without the mount runs on the drive, and its detail says which.

The detail of a run that was given stored RAM settings names two byte counts:
``ram_peak_bytes``, the most the folder was seen to hold, and
``drive_write_bytes``, what the kernel counted as written to a drive by the
command and the children it reaped (tmpfs writes are not in that count).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
import signal
import stat
import subprocess
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_settings import (
    ModelLabWorkProcessRequest,
    ModelLabWorkProcessResult,
    ModelLabWorkRamGrant,
    ModelLabWorkRamRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_shell_work_runner import (
    load_ram_run_config,
)
from omnimarket.nodes.node_lane_guard_unit_effect.runtime_lane_guard_host import (
    MEM_CEILING_BYTES,
    UNIT_PREFIX,
)


def set_unit_memory_max(unit: str, limit_bytes: int) -> None:
    """Set the running user unit's memory limit; a failure is read back, not raised."""
    subprocess.run(
        [
            "systemctl",
            "--user",
            "set-property",
            "--runtime",
            unit,
            f"MemoryMax={limit_bytes}",
        ],
        capture_output=True,
        timeout=load_ram_run_config().memory_set_timeout_seconds,
        check=False,
    )


class HandlerLabWorkProcessEffect:
    """EFFECT handler: start one command, hold it to its limits, report its end."""

    def __init__(
        self,
        *,
        mounts: Path = Path("/proc/self/mounts"),
        proc_cgroup: Path = Path("/proc/self/cgroup"),
        cgroup_root: Path = Path("/sys/fs/cgroup"),
        set_memory_max: Callable[[str, int], None] = set_unit_memory_max,
        statvfs: Callable[[Path], os.statvfs_result] = os.statvfs,
    ) -> None:
        self._mounts = mounts
        self._proc_cgroup = proc_cgroup
        self._cgroup_root = cgroup_root
        self._set_memory_max = set_memory_max
        self._statvfs = statvfs

    def handle(self, request: ModelLabWorkProcessRequest) -> ModelLabWorkProcessResult:
        ram = request.ram
        env = request.env
        grant: ModelLabWorkRamGrant | None = None
        ram_word = ""
        ram_peak = drive_bytes = 0
        process: subprocess.Popen[bytes] | None = None
        poll = 0.0
        argv = request.argv
        #: Set for a guarded command given RAM settings: how long its guard has to
        #: end it, since the command is not in the guard's process group.
        guard_wait: float | None = None

        def result(
            status: EnumLabWorkUnitStatus,
            *,
            exit_code: int | None = None,
            detail: str = "",
        ) -> ModelLabWorkProcessResult:
            facts = ""
            if ram is not None and process is not None:
                facts = (
                    f"{ram_word}; ram_peak_bytes={ram_peak}; "
                    f"drive_write_bytes={drive_bytes}"
                )
            return ModelLabWorkProcessResult(
                status=status,
                started=process is not None,
                exit_code=exit_code,
                duration_seconds=0.0 if process is None else time.monotonic() - started,
                detail="; ".join(part for part in (detail, facts) if part),
            )

        started = time.monotonic()
        try:
            if ram is not None:
                config = load_ram_run_config()
                poll = config.poll_seconds
                if self._guard_limit_at(argv, config.guard_limit_flag) is not None:
                    guard_wait = config.guard_stop_seconds
                grant = self._open_ram_run(
                    ModelLabWorkRamRequest(
                        ram=ram,
                        argv=argv,
                        run_key=request.drive_tmp.name,
                        kind=request.kind,
                        restartable=not request.code_draft
                        and (
                            request.kind in config.restartable_kinds or request.test_run
                        ),
                        work_root=request.work_root,
                    ),
                    config.folder,
                )
                ram_word = grant.word
                if grant.refusal:
                    return result(EnumLabWorkUnitStatus.REFUSED, detail=grant.refusal)
                if grant.folder is not None:
                    env = self._ram_env(request.env, grant.folder)
                    argv = grant.argv or request.argv

            started = time.monotonic()
            deadline = started + request.timeout_seconds
            budget = request.file_entry_budget
            mode = "wb"
            while True:
                run_tmp = (
                    request.drive_tmp
                    if grant is None or grant.folder is None
                    else grant.folder / "tmp"
                )
                code: int | None = None
                over_budget = False
                fall_back = ""
                with request.log.open(mode) as out:
                    if mode == "ab":
                        out.write(f"--- {ram_word}; run again on the drive\n".encode())
                        out.flush()
                    process = subprocess.Popen(
                        list(argv),
                        cwd=request.tree,
                        stdout=out,
                        stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        env=env,
                        start_new_session=True,
                    )
                    while code is None and not fall_back:
                        step = max(0.0, deadline - time.monotonic())
                        if budget is not None:
                            step = min(request.budget_poll_seconds, step)
                        if ram is None:
                            with contextlib.suppress(subprocess.TimeoutExpired):
                                code = process.wait(timeout=step)
                        else:
                            code, written = self._wait_counting(
                                process, min(poll, step)
                            )
                            drive_bytes += written
                        if grant is not None:
                            used, fall_back = self._ram_reading(grant, code)
                            ram_peak = max(ram_peak, used)
                        if code is not None or fall_back:
                            break
                        over_budget = self._over_budget(run_tmp, budget)
                        if over_budget or time.monotonic() >= deadline:
                            drive_bytes += self._stop(process, guard_wait)
                            if over_budget:
                                break
                            return result(
                                EnumLabWorkUnitStatus.TIMED_OUT,
                                detail=f"killed after {request.timeout_seconds}s",
                            )
                if not fall_back:
                    break
                # A process the command left behind must not write on.
                drive_bytes += self._stop(process, guard_wait)
                ram_word = fall_back
                self._close_ram_run(grant)
                grant, env, argv, mode = None, request.env, request.argv, "ab"
            if over_budget or self._over_budget(run_tmp, budget):
                return result(
                    EnumLabWorkUnitStatus.INFRA_ERROR,
                    detail=(
                        f"{request.budget_exceeded_reason}: the run's temp folder "
                        f"passed {budget} entries; ended"
                    ),
                )
            return result(EnumLabWorkUnitStatus.COMPLETED, exit_code=code)
        except (OSError, subprocess.SubprocessError) as exc:
            return result(
                EnumLabWorkUnitStatus.INFRA_ERROR, detail=f"{type(exc).__name__}: {exc}"
            )
        finally:
            if process is not None and process.returncode is None:
                self._stop(process, guard_wait)
            self._close_ram_run(grant)

    def _over_budget(self, folder: Path, budget: int | None) -> bool:
        return budget is not None and self._count_entries(folder, budget) > budget

    @staticmethod
    def _count_entries(root: Path, budget: int) -> int:
        count = 0
        stack: list[Path] = [root]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        count += 1
                        if count > budget:
                            return count
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(Path(entry.path))
                        except OSError:
                            continue
            except OSError:
                continue
        return count

    @staticmethod
    def _wait_counting(
        process: subprocess.Popen[bytes], seconds: float
    ) -> tuple[int | None, int]:
        """Wait up to ``seconds``; the exit code and the bytes the ended process
        and the children it reaped caused to be written to a drive."""
        end = time.monotonic() + seconds
        while True:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
            if pid:
                process.returncode = os.waitstatus_to_exitcode(status)
                return process.returncode, usage.ru_oublock * 512
            if time.monotonic() >= end:
                return None, 0
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))

    @classmethod
    def _stop(cls, process: subprocess.Popen[bytes], guard_wait: float | None) -> int:
        """End the command; the drive bytes it had caused. A guard is asked to end
        its own scope first, then the process group is killed."""
        written = 0
        if guard_wait is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(process.pid, signal.SIGTERM)
            _, written = cls._wait_counting(process, guard_wait)
        return written + cls._kill(process)

    @staticmethod
    def _guard_limit_at(argv: tuple[str, ...], flag: str) -> int | None:
        """Where a lane guard command states its memory limit: the index of the
        word after ``flag``; ``None`` when ``argv`` names no lane guard."""
        words = argv[: argv.index("--")] if "--" in argv else ()
        try:
            unit = words[words.index("--unit") + 1]
            at = words.index(flag) + 1
            int(words[at])
        except (ValueError, IndexError):
            return None
        return at if unit.startswith(UNIT_PREFIX) else None

    @staticmethod
    def _kill(process: subprocess.Popen[bytes]) -> int:
        """Kill the command's process group and reap it; the drive bytes it had
        caused, 0 when it was already reaped."""
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        if process.returncode is not None:
            return 0
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
        return usage.ru_oublock * 512

    @staticmethod
    def _ram_env(env: dict[str, str], folder: Path) -> dict[str, str]:
        """``env`` with the temp folder and the package environment in ``folder``.
        An environment the caller named stays where the caller put it."""
        tmp = str(folder / "tmp")
        placed = {**env, "TMPDIR": tmp, "PYTEST_DEBUG_TEMPROOT": tmp}
        placed.setdefault("UV_PROJECT_ENVIRONMENT", str(folder / "venv"))
        # The package store stays on the drive, so uv cannot link from it.
        placed.setdefault("UV_LINK_MODE", "copy")
        return placed

    def _open_ram_run(
        self,
        request: ModelLabWorkRamRequest,
        folder_name: str,
    ) -> ModelLabWorkRamGrant:
        """One folder for one run under the RAM root, or the word saying why not.

        Under one lock: folders whose run no longer holds them are removed, the
        share is reserved against the mount, and the memory limit that holds the
        command grows by the share. That is the lane guard's limit in a guarded
        command; else this process's own, and the start is refused if it cannot.
        """
        share = request.ram.share_bytes
        root = Path(request.ram.root)

        def drive(why: str) -> ModelLabWorkRamGrant:
            return ModelLabWorkRamGrant(word=f"ram-fallback: {why}")

        if not request.restartable:
            return drive(f"a {request.kind} run cannot be run again on the drive")
        guard_at = self._guard_limit_at(
            request.argv, load_ram_run_config().guard_limit_flag
        )
        raised = 0 if guard_at is None else int(request.argv[guard_at]) + share
        if raised > MEM_CEILING_BYTES:
            return drive("the lane guard limit cannot grow by the share")
        try:
            real, work = root.resolve(), request.work_root.resolve()
            if not real.is_dir() or self._filesystem_of(real, self._mounts) != "tmpfs":
                return drive("no-mount")
            if work.is_relative_to(real) or real.is_relative_to(work):
                return drive("the work root and the RAM root overlap")
            base = real / folder_name
            with (real / f".{folder_name}.lock").open("a") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                base.mkdir(exist_ok=True)
                held = self._sweep_ram(base)
                space = self._statvfs(real)
                if (held + 1) * share > space.f_blocks * space.f_frsize or (
                    share > space.f_bavail * space.f_frsize
                ):
                    return drive("no-room")
                folder = base / request.run_key
                (folder / "tmp").mkdir(parents=True)
                lock_fd = os.open(folder, os.O_RDONLY)
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                # A guarded command and its RAM files are held by the guard's
                # scope, not by this process's unit.
                unit, limit = self._job_limit() if guard_at is None else ("", None)
                if limit is not None:
                    self._set_memory_max(unit, limit + share)
                    _, grown = self._job_limit()
                    if grown is not None and grown < limit + share:
                        os.close(lock_fd)
                        shutil.rmtree(folder, ignore_errors=True)
                        return ModelLabWorkRamGrant(
                            refusal=(
                                f"ram-refused: the memory limit of {unit} is {limit} "
                                f"bytes and could not grow by the RAM share of "
                                f"{share} bytes; nothing was run"
                            )
                        )
        except (OSError, subprocess.SubprocessError) as exc:
            return drive(f"{type(exc).__name__} on the RAM root")
        argv: tuple[str, ...] = ()
        word = "ram-used"
        if guard_at is not None:
            argv = (
                *request.argv[:guard_at],
                str(raised),
                *request.argv[guard_at + 1 :],
            )
            word = f"ram-used; memory_limit_bytes={raised}"
        return ModelLabWorkRamGrant(
            folder=folder,
            lock_fd=lock_fd,
            word=word,
            share_bytes=share,
            grown_unit=unit if limit is not None else "",
            argv=argv,
        )

    @classmethod
    def _ram_reading(
        cls, grant: ModelLabWorkRamGrant, exit_code: int | None
    ) -> tuple[int, str]:
        """The bytes the run holds in RAM, and why it must run again on the
        drive, empty when it need not. A run that ended with exit 0 is not run
        again."""
        folder = grant.folder
        if folder is None:
            return 0, ""
        emptied = not (folder / "tmp").is_dir()
        used = 0 if emptied else cls._bytes_under(folder)
        if exit_code == 0:
            return used, ""
        if emptied:
            return used, "ram-fallback: emptied"
        if used > grant.share_bytes:
            return used, "ram-fallback: over-share"
        return used, ""

    def _close_ram_run(self, grant: ModelLabWorkRamGrant | None) -> None:
        """Remove the run's folder and take its share back off the job's limit."""
        if grant is None or grant.folder is None:
            return
        self._remove_ram_folder(grant.folder)
        if grant.lock_fd is not None:
            with contextlib.suppress(OSError):
                os.close(grant.lock_fd)
        if grant.grown_unit:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                unit, limit = self._job_limit()
                if unit == grant.grown_unit and limit is not None:
                    self._set_memory_max(unit, limit - grant.share_bytes)

    @staticmethod
    def _filesystem_of(path: Path, mounts: Path) -> str:
        """The type of the filesystem ``path`` is on, from the mount table."""
        best, kind = -1, ""
        for line in mounts.read_text(encoding="utf-8").splitlines():
            words = line.split()
            if len(words) < 3:
                continue
            point = Path(words[1].replace("\\040", " "))
            # A later line over the same point is the mount on top.
            if path.is_relative_to(point) and len(point.parts) >= best:
                best, kind = len(point.parts), words[2]
        return kind

    def _job_limit(self) -> tuple[str, int | None]:
        """This process's unit and its memory limit; ``None`` when it has none."""
        try:
            path = next(
                line.split("::", 1)[1]
                for line in self._proc_cgroup.read_text(encoding="utf-8").splitlines()
                if line.startswith("0::")
            )
            text = (self._cgroup_root / path.lstrip("/") / "memory.max").read_text(
                encoding="utf-8"
            )
        except (OSError, StopIteration):
            return "", None
        value = text.strip()
        return PurePosixPath(path).name, None if value == "max" else int(value)

    @classmethod
    def _sweep_ram(cls, base: Path) -> int:
        """Remove folders no run holds (a killed serve process leaves them);
        the number of folders still held."""
        held = 0
        for folder in base.iterdir():
            try:
                fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            except OSError:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                cls._remove_ram_folder(folder)
            except BlockingIOError:
                held += 1
            finally:
                os.close(fd)
        return held

    @staticmethod
    def _remove_ram_folder(folder: Path) -> None:
        """Remove a run's RAM folder, folders a test left read-only included."""
        for current, folders, _ in os.walk(folder):
            for name in folders:
                path = os.path.join(current, name)
                if not os.path.islink(path):
                    with contextlib.suppress(OSError):
                        os.chmod(path, stat.S_IMODE(os.stat(path).st_mode) | 0o700)
        shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def _bytes_under(folder: Path) -> int:
        """The bytes the files and folders under ``folder`` occupy."""
        total = 0
        stack = [str(folder)]
        while stack:
            try:
                with os.scandir(stack.pop()) as entries:
                    for entry in entries:
                        try:
                            total += entry.stat(follow_symlinks=False).st_blocks * 512
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                        except OSError:
                            continue
            except OSError:
                continue
        return total


__all__ = ["HandlerLabWorkProcessEffect"]
