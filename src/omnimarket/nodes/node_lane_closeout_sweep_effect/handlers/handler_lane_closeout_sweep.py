# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Close out every ended lane on this host, whichever launcher started it (OMN-23375).

A lane's trees and run directory live on the host it ran on, so the host closes them out. A lane has
ended when its context directory holds an end marker older than the grace, when a context directory with
no marker and no live process is older than the orphan age, or when a lane directory has no context
directory at all and is older than the orphan age. Each ended lane's trees go through the lane closeout
handler (unpushed commits to a WIP branch, uncommitted changes to a salvage branch, then removal). What is left of
the worktree folder, the run folder and the context folder are then each read by the folder handler, saved on
this host where they hold work nothing else holds, and removed only when its decision says so (OMN-28854); one
record per lane run says what became of each.
"""

from __future__ import annotations

import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.lane_closeout.enum_lane_folder_kind import EnumLaneFolderKind
from omnimarket.models.lane_closeout.enum_lane_folder_state import (
    EnumLaneFolderState,
)
from omnimarket.models.lane_closeout.enum_lane_folder_word import EnumLaneFolderWord
from omnimarket.models.lane_closeout.enum_lane_guard_verdict import (
    EnumLaneGuardVerdict,
)
from omnimarket.models.lane_closeout.model_lane_closeout_folder_outcome import (
    ModelLaneCloseoutFolderOutcome,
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
from omnimarket.models.lane_closeout.model_lane_folder_facts import (
    ModelLaneFolderFacts,
)
from omnimarket.models.lane_closeout.model_lane_folder_request import (
    ModelLaneFolderRequest,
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


def _runs_roots(settings: ModelLaneCloseoutSweepSettings) -> tuple[Path, ...]:
    """The run roots to scan: ``runs_root`` first, then each ``extra_runs_roots`` entry, each once."""
    roots: list[Path] = []
    for raw in (settings.runs_root, *settings.extra_runs_roots):
        root = Path(raw).expanduser()
        if root not in roots:
            roots.append(root)
    return tuple(roots)


# The settings without which no folder of a lane is removed.
FOLDER_SETTINGS = (
    "saved_dir",
    "throwaway_names",
    "secret_names",
    "secret_action",
    "outbox_names",
    "save_max_bytes",
)
_IN_PROGRESS = (
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "rebase-merge",
    "rebase-apply",
)
_SAVE_ERRORS = (
    OSError,
    subprocess.CalledProcessError,
    tarfile.TarError,
    EOFError,
    KeyError,
    zlib.error,
)


def missing_folder_settings(settings: ModelLaneCloseoutSweepSettings) -> list[str]:
    """The names of the folder settings the overlay does not declare."""
    return [name for name in FOLDER_SETTINGS if getattr(settings, name) is None]


class _UnreadableError(Exception):
    """Something in the folder cannot be read or cannot be saved; the message is the record's reason."""


@dataclass
class _Reading:
    """What one folder holds. ``files`` maps each path to save to its digest or link target."""

    kind: EnumLaneFolderKind
    readable: bool = True
    why: str = ""
    changed: int | None = None
    untracked: int | None = None
    unpushed: int | None = None
    unsaved_files: int | None = None
    throwaway: int = 0
    secrets: int = 0
    secret_in_commits: bool = False
    unsent_rows: bool = False
    head: str = ""
    size: int = 0
    too_large: bool = False
    files: dict[str, str] = field(default_factory=dict)
    index: dict[str, str] = field(default_factory=dict)
    deleted: list[str] = field(default_factory=list)

    def signature(self) -> tuple[object, ...]:
        return (self.head, self.files, self.index, self.deleted, self.unpushed)


def _git(tree: Path, *argv: str) -> subprocess.CompletedProcess[bytes]:
    """Git on this tree alone: no inherited location, no walk above the folder, no index write."""
    env = scrub_git_location_env()
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_CEILING_DIRECTORIES=str(tree.parent),
    )
    return subprocess.run(
        ["git", "-C", str(tree), *argv], check=False, capture_output=True, env=env
    )


def _read_git(tree: Path, *argv: str) -> bytes:
    done = _git(tree, *argv)
    if done.returncode:
        raise _UnreadableError("git-unreadable")
    return done.stdout


def _nul(raw: bytes) -> list[str]:
    return [os.fsdecode(part) for part in raw.split(b"\0") if part]


def _matches(parts: tuple[str, ...], patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(p, pattern) for p in parts for pattern in patterns)


def _digest(path: Path) -> str:
    """The sha256 of a file, or the target of a link, read now."""
    if path.is_symlink():
        return f"link:{os.readlink(path)}"
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _file_count(path: Path) -> int:
    return sum(len(files) for _, _, files in os.walk(path))


class _FolderReader:
    """Read one folder without changing it."""

    def __init__(self, folder: Path, settings: ModelLaneCloseoutSweepSettings) -> None:
        self.folder = folder
        self.throwaway = settings.throwaway_names or ()
        self.secret = settings.secret_names or ()
        self.outbox = settings.outbox_names or ()
        self.max_bytes = settings.save_max_bytes or 0

    def read(self) -> _Reading:
        dot_git = self.folder / ".git"
        kind = EnumLaneFolderKind.NO_TREE
        try:
            if os.path.lexists(dot_git):
                kind = EnumLaneFolderKind.STANDALONE_CLONE
                if not dot_git.is_dir():
                    kind = EnumLaneFolderKind.LINKED_TREE
                return self._tree(kind)
            return self._no_tree(kind)
        except _UnreadableError as exc:
            return _Reading(kind=kind, readable=False, why=str(exc))
        except OSError as exc:
            return _Reading(
                kind=kind, readable=False, why=f"unreadable:{type(exc).__name__}"
            )

    def _take(self, reading: _Reading, relative: str) -> bool:
        """Count one file that only this folder holds; True when it is to be saved."""
        parts = Path(relative).parts
        path = self.folder / relative
        if _matches(parts, self.throwaway):
            reading.throwaway += 1
            return False
        if _matches(parts, self.secret):
            reading.secrets += 1
            return False
        mode = path.lstat().st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
            reading.throwaway += 1  # a socket or a pipe holds no bytes
            return False
        if _matches(parts[-1:], self.outbox) and path.read_bytes().strip():
            reading.unsent_rows = True
        reading.size += path.lstat().st_size
        reading.files[relative] = ""
        return True

    def _finish(self, reading: _Reading) -> _Reading:
        """Digest what is to be saved, unless it is already over the declared size."""
        reading.too_large = reading.size > self.max_bytes
        if not reading.too_large:
            for relative in reading.files:
                reading.files[relative] = _digest(self.folder / relative)
        return reading

    def _no_tree(self, kind: EnumLaneFolderKind) -> _Reading:
        reading = _Reading(kind=kind)

        def refuse(error: OSError) -> None:
            raise _UnreadableError(f"unreadable:{type(error).__name__}")

        count = 0
        for current, directories, files in os.walk(self.folder, onerror=refuse):
            base = Path(current).relative_to(self.folder)
            if ".git" in (*directories, *files) and not _matches(
                base.parts, self.throwaway
            ):
                raise _UnreadableError("nested-repository")
            links = [d for d in directories if (Path(current) / d).is_symlink()]
            for name in sorted((*files, *links)):
                count += self._take(reading, (base / name).as_posix())
        reading.unsaved_files = count
        return self._finish(reading)

    def _tree(self, kind: EnumLaneFolderKind) -> _Reading:
        tree = self.folder
        top = os.fsdecode(_read_git(tree, "rev-parse", "--show-toplevel")).rstrip("\n")
        if Path(top).resolve() != tree.resolve():
            raise _UnreadableError("git-answers-for-another-folder")
        dirs = os.fsdecode(
            _read_git(
                tree,
                "rev-parse",
                "--path-format=absolute",
                "--git-dir",
                "--git-common-dir",
            )
        ).splitlines()
        if dirs[0] == dirs[1]:
            kind = EnumLaneFolderKind.STANDALONE_CLONE
        if any((Path(dirs[0]) / name).exists() for name in _IN_PROGRESS):
            raise _UnreadableError("operation-in-progress")
        if any(
            line[0].islower() or line[0] == "S"
            for line in _nul(_read_git(tree, "ls-files", "-v", "-z"))
        ):
            raise _UnreadableError("index-hides-changes")
        for line in _nul(_read_git(tree, "ls-files", "-s", "-z")):
            entry, _, relative = line.partition("\t")
            below = tree / relative
            if entry.startswith("160000") and below.is_dir() and any(below.iterdir()):
                raise _UnreadableError("nested-repository")
        reading = _Reading(kind=kind)
        status = _git(
            tree,
            "status",
            "--porcelain=v1",
            "-z",
            "--no-renames",
            "--untracked-files=all",
            "--ignored=traditional",
        )
        if status.returncode or b"could not" in status.stderr:
            raise _UnreadableError("status-unreadable")
        changed = untracked = ignored = 0
        for line in _nul(status.stdout):
            code, relative = line[:2], line[3:]
            path = tree / relative
            if relative.endswith("/") or (path.is_dir() and not path.is_symlink()):
                if not _matches(Path(relative).parts, self.throwaway):
                    raise _UnreadableError("nested-repository")
                reading.throwaway += 1
            elif code == "??":
                untracked += self._take(reading, relative)
            elif code == "!!":
                ignored += self._take(reading, relative)
            elif _matches(Path(relative).parts, self.secret):
                reading.secrets += 1
                reading.secret_in_commits = True
            else:
                changed += 1
                if os.path.lexists(path):
                    reading.size += path.lstat().st_size
                    reading.files[relative] = ""
                else:
                    reading.deleted.append(relative)
                # staged and then edited again: the index holds bytes the file no longer has
                if code[0] not in " D" and code[1] != " ":
                    blob = _read_git(tree, "cat-file", "blob", f":{relative}")
                    reading.size += len(blob)
                    reading.index[relative] = hashlib.sha256(blob).hexdigest()
        reading.changed, reading.untracked = changed, untracked
        reading.unsaved_files = ignored
        reading.head = os.fsdecode(_read_git(tree, "rev-parse", "HEAD")).strip()
        reading.unpushed = int(
            _read_git(tree, "rev-list", "--count", "HEAD", "--not", "--remotes")
        )
        if reading.unpushed:
            names = _nul(
                _read_git(
                    tree,
                    "log",
                    "--format=",
                    "--name-only",
                    "-z",
                    "HEAD",
                    "--not",
                    "--remotes",
                )
            )
            reading.secret_in_commits = reading.secret_in_commits or any(
                _matches(Path(name.strip()).parts, self.secret) for name in names
            )
        return self._finish(reading)


class _SavedCopy:
    """Write one folder's unsaved work to the declared folder and read it back."""

    def __init__(self, folder: Path, reading: _Reading, limit: int) -> None:
        self.folder = folder
        self.reading = reading
        self.limit = limit

    def target(self, saved_dir: Path, run: str, role: str) -> Path:
        content = json.dumps(
            [
                self.reading.head,
                self.reading.files,
                self.reading.index,
                self.reading.deleted,
            ],
            sort_keys=True,
        )
        key = hashlib.sha256(os.fsencode(content)).hexdigest()[:16]
        return saved_dir / f"{run}.{role}.{key}.tar.gz"

    def write(self, target: Path) -> None:
        """Keep a copy that already reads back (a sweep killed before the removal); else write one."""
        if target.is_file():
            try:
                self.read_back(target)
                return
            except _SAVE_ERRORS:
                target.unlink()
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(prefix="saving-", dir=target.parent) as held:
            part = Path(held) / "copy.tar.gz"
            bundle = Path(held) / "commits.bundle"
            if self.reading.unpushed:
                _git(
                    self.folder,
                    "bundle",
                    "create",
                    str(bundle),
                    "HEAD",
                    "--not",
                    "--remotes",
                ).check_returncode()
                if self.reading.size + bundle.stat().st_size > self.limit:
                    raise OSError("over the declared size")
            manifest = {
                "head": self.reading.head,
                "files": self.reading.files,
                "index": self.reading.index,
                "deleted": self.reading.deleted,
                "bundle": _digest(bundle) if self.reading.unpushed else "",
            }
            with tarfile.open(part, "w:gz") as archive:
                for relative in self.reading.files:
                    archive.add(
                        self.folder / relative,
                        arcname=f"files/{relative}",
                        recursive=False,
                    )
                for relative in self.reading.index:
                    blob = _git(self.folder, "cat-file", "blob", f":{relative}")
                    blob.check_returncode()
                    self._add(archive, f"index/{relative}", blob.stdout)
                if self.reading.unpushed:
                    archive.add(bundle, arcname="commits.bundle")
                self._add(
                    archive, "manifest.json", json.dumps(manifest).encode("ascii")
                )
            part.chmod(0o600)
            with part.open("rb") as handle:
                os.fsync(handle.fileno())
            part.replace(target)

    @staticmethod
    def _add(archive: tarfile.TarFile, name: str, data: bytes) -> None:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = 0o600
        archive.addfile(info, io.BytesIO(data))

    def read_back(self, target: Path) -> None:
        """Every unsaved file, byte for byte, out of the saved copy; raises when one differs."""
        with tarfile.open(target, "r:gz") as archive:
            for relative in self.reading.files:
                member = archive.getmember(f"files/{relative}")
                on_disk = _digest(self.folder / relative)
                if member.issym():
                    saved = f"link:{member.linkname}"
                else:
                    saved = self._member_digest(archive, member)
                if saved != on_disk:
                    raise OSError(f"saved copy differs: {relative}")
            for relative, digest in self.reading.index.items():
                member = archive.getmember(f"index/{relative}")
                if self._member_digest(archive, member) != digest:
                    raise OSError(f"saved index content differs: {relative}")
            if self.reading.unpushed:
                self._read_bundle(archive)

    @staticmethod
    def _member_digest(archive: tarfile.TarFile, member: tarfile.TarInfo) -> str:
        source = archive.extractfile(member)
        if source is None:
            raise OSError(f"saved copy holds no bytes for {member.name}")
        with source:
            return hashlib.sha256(source.read()).hexdigest()

    def _read_bundle(self, archive: tarfile.TarFile) -> None:
        """The saved bundle names the tree's head and unpacks."""
        source = archive.extractfile("commits.bundle")
        if source is None:
            raise OSError("saved copy holds no commits")
        with source, tempfile.TemporaryDirectory(prefix="read-back-") as held:
            bundle = Path(held) / "commits.bundle"
            bundle.write_bytes(source.read())
            common = _git(
                self.folder,
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            )
            common.check_returncode()
            scratch = Path(held) / "read.git"
            _git(Path(held), "init", "-q", "--bare", str(scratch)).check_returncode()
            alternates = scratch / "objects" / "info" / "alternates"
            alternates.parent.mkdir(parents=True, exist_ok=True)
            alternates.write_bytes(common.stdout.rstrip(b"\n") + b"/objects\n")
            unpacked = _git(scratch, "bundle", "unbundle", str(bundle))
            unpacked.check_returncode()
            if not unpacked.stdout.startswith(self.reading.head.encode("ascii")):
                raise OSError("saved commits do not end at the tree's head")


def decide_lane_folder(facts: ModelLaneFolderFacts) -> EnumLaneFolderWord:
    """Answer the one word for one folder of an ended lane: remove, save_first or keep.

    Anything unknown or unread answers keep, never remove. An empty list of trees is not a fact
    that permits anything.
    """
    if not facts.settings_complete:
        return EnumLaneFolderWord.KEEP
    if not facts.readable:
        return EnumLaneFolderWord.KEEP
    if facts.live_process_inside is not False:
        return EnumLaneFolderWord.KEEP
    if facts.held_by_other:
        return EnumLaneFolderWord.KEEP
    if facts.unsent_ledger_rows:
        return EnumLaneFolderWord.KEEP
    if facts.save_failed:
        return EnumLaneFolderWord.KEEP
    if facts.secret_in_commits:
        return EnumLaneFolderWord.KEEP
    if facts.secret_files > 0 and not facts.secrets_leave_with_folder:
        return EnumLaneFolderWord.KEEP
    if facts.save_max_bytes is None or facts.unsaved_bytes > facts.save_max_bytes:
        return EnumLaneFolderWord.KEEP
    if facts.kind in (EnumLaneFolderKind.STANDALONE_CLONE, EnumLaneFolderKind.MISSING):
        return EnumLaneFolderWord.KEEP

    if facts.kind == EnumLaneFolderKind.LINKED_TREE:
        if (
            facts.changed is None
            or facts.untracked is None
            or facts.unpushed is None
            or facts.unsaved_files is None
        ):
            return EnumLaneFolderWord.KEEP
        counts: tuple[int, int, int, int] = (
            facts.changed,
            facts.untracked,
            facts.unpushed,
            facts.unsaved_files,
        )
    elif facts.kind == EnumLaneFolderKind.NO_TREE:
        if facts.unsaved_files is None:
            return EnumLaneFolderWord.KEEP
        counts_no_tree: tuple[int] = (facts.unsaved_files,)
        if any(count > 0 for count in counts_no_tree) and not facts.saved_and_read_back:
            return EnumLaneFolderWord.SAVE_FIRST
        return EnumLaneFolderWord.REMOVE
    else:
        return EnumLaneFolderWord.KEEP

    if any(count > 0 for count in counts) and not facts.saved_and_read_back:
        return EnumLaneFolderWord.SAVE_FIRST

    return EnumLaneFolderWord.REMOVE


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
        # A lane never recorded goes first: kept folders are retried every tick and must not take its place.
        pending = sorted(
            (e for e in ended if not self._complete(records, e.run)),
            key=lambda e: self._recorded(records, e.run),
        )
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
                record = self._close(request, item, lane_dir, records)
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
        records: Path,
    ) -> ModelLaneCloseoutRecord:
        prefix = request.settings.salvage_branch_prefix
        outcomes: list[ModelLaneCloseoutTreeOutcome] = []
        folders: list[ModelLaneCloseoutFolderOutcome] = []
        error = ""
        run_dir_removed = False
        may_remove = not missing_folder_settings(request.settings)
        previous = self._previous_folders(records, item.run)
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
                    remove=may_remove and not guarded,
                )
                result = self._closeout.handle(closeout)
                if guarded:
                    # A tree the end record says holds unpushed work is removed only once that work is pushed.
                    if (
                        may_remove
                        and result.verdict is EnumLaneGuardVerdict.WIP
                        and result.wip_push
                    ):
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
            # No tree below the worktree folder, or every one gone, says nothing about these folders: each is read.
            asked = self._folder_requests(request, item, lane_dir)
            trees_kept = not all(o.removed for o in outcomes)
            for ask in asked:
                held = trees_kept or (
                    ask.role == "context-folder" and self._any_kept(folders)
                )
                folders.append(
                    self._folder(ask.model_copy(update={"held_by_other": held}))
                )
            # The entry is on disk before a folder goes, so none is ever gone without one.
            self._write_record(
                records,
                self._record(
                    request,
                    item,
                    outcomes,
                    folders,
                    previous,
                    end_record,
                    end_record_error,
                    run_dir_removed=False,
                    complete=False,
                ),
            )
            for index, ask in enumerate(asked):
                held = trees_kept or (
                    ask.role == "context-folder" and self._any_kept(folders[:index])
                )
                if folders[index].word is EnumLaneFolderWord.REMOVE:
                    folders[index] = self._folder(
                        ask.model_copy(update={"held_by_other": held, "remove": True})
                    )
            run_dir_removed = all(
                f.state in (EnumLaneFolderState.REMOVED, EnumLaneFolderState.ABSENT)
                for f in folders
            )
        except (
            Exception
        ) as exc:  # one lane's failure is its record, not the sweep's end
            error = f"{type(exc).__name__}: {exc}"[:300]
        return self._record(
            request,
            item,
            outcomes,
            folders,
            previous,
            end_record,
            end_record_error,
            run_dir_removed=run_dir_removed,
            complete=not error and run_dir_removed and not lane_dir.exists(),
            error=error,
        )

    def _folder_requests(
        self,
        request: ModelLaneCloseoutSweepRequest,
        item: _Ended,
        lane_dir: Path,
    ) -> list[ModelLaneFolderRequest]:
        """The folders of one lane beside its trees: what is left of its worktree folder, then its run folder,
        then its context folder, which holds the end marker and so goes last."""
        settings = request.settings
        worktrees = lane_dir.parent
        forbidden = tuple(str(p) for p in (worktrees, *_runs_roots(settings)))
        targets = (
            [("worktree-folder", lane_dir, worktrees)] if lane_dir.is_dir() else []
        )
        if item.root is not None:
            targets += [
                (role, path, item.root)
                for role, path in (
                    ("run-folder", item.workdir),
                    ("context-folder", item.context),
                )
                if path is not None
            ]
        return [
            ModelLaneFolderRequest(
                correlation_id=request.correlation_id,
                role=role,
                lane=item.lane,
                run=item.run,
                path=str(path),
                root=str(root),
                settings=settings,
                forbidden_save_roots=forbidden,
                remove=False,
            )
            for role, path, root in targets
        ]

    @staticmethod
    def _any_kept(folders: list[ModelLaneCloseoutFolderOutcome]) -> bool:
        return any(
            f.state in (EnumLaneFolderState.KEPT, EnumLaneFolderState.PARTLY_REMOVED)
            for f in folders
        )

    def _previous_folders(
        self, records: Path, run: str
    ) -> tuple[ModelLaneCloseoutFolderOutcome, ...]:
        try:
            text = (records / f"{run}.json").read_text(encoding="utf-8")
            return ModelLaneCloseoutRecord.model_validate_json(text).folders
        except (OSError, ValueError):
            return ()

    def _record(
        self,
        request: ModelLaneCloseoutSweepRequest,
        item: _Ended,
        outcomes: list[ModelLaneCloseoutTreeOutcome],
        folders: list[ModelLaneCloseoutFolderOutcome],
        previous: tuple[ModelLaneCloseoutFolderOutcome, ...],
        end_record: ModelLaneGuardEndRecord | None,
        end_record_error: str,
        *,
        run_dir_removed: bool,
        complete: bool,
        error: str = "",
    ) -> ModelLaneCloseoutRecord:
        # An earlier sweep's saved copy or removal stays named after its folder is gone.
        now = {(f.role, f.saved_digest) for f in folders}
        gone = {f.role for f in folders if f.state is EnumLaneFolderState.ABSENT}
        earlier = [
            f
            for f in previous
            if (f.saved_digest and (f.role, f.saved_digest) not in now)
            or (
                f.role in gone
                and f.state
                in (
                    EnumLaneFolderState.PLANNED,
                    EnumLaneFolderState.REMOVED,
                    EnumLaneFolderState.PARTLY_REMOVED,
                )
            )
        ]
        return ModelLaneCloseoutRecord(
            lane=item.lane,
            run=item.run,
            host=request.host,
            closed_at=datetime.fromtimestamp(request.now, UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            ended_by=item.ended_by,
            trees=tuple(outcomes),
            folders=(*earlier, *folders),
            end_record=end_record,
            end_record_error=end_record_error,
            run_dir_removed=run_dir_removed,
            complete=complete,
            error=error,
        )

    def _folder(
        self, request: ModelLaneFolderRequest
    ) -> ModelLaneCloseoutFolderOutcome:
        """One folder of an ended lane: read it, ask the decision, save, read back, remove."""
        folder = Path(request.path)
        settings = request.settings
        if not os.path.lexists(folder):
            return self._outcome(
                request,
                _Reading(kind=EnumLaneFolderKind.MISSING),
                EnumLaneFolderWord.KEEP,
                EnumLaneFolderState.ABSENT,
                reason="not-there",
            )
        missing = missing_folder_settings(settings)
        if missing:
            dot_git = folder / ".git"
            kind = EnumLaneFolderKind.NO_TREE
            if os.path.lexists(dot_git):
                kind = EnumLaneFolderKind.STANDALONE_CLONE
                if not dot_git.is_dir():
                    kind = EnumLaneFolderKind.LINKED_TREE
            reading = _Reading(kind=kind)
        elif folder.is_symlink() or folder.parent != Path(request.root):
            reading = _Reading(
                kind=EnumLaneFolderKind.NO_TREE,
                readable=False,
                why="not-a-folder-directly-under-its-root",
            )
        else:
            reading = _FolderReader(folder, settings).read()
        facts = self._facts(request, reading, not missing)
        word = decide_lane_folder(facts)
        saved_path = saved_digest = save_error = ""
        if word is EnumLaneFolderWord.SAVE_FIRST:
            try:
                saved_path, saved_digest = self._save(request, reading)
                facts = facts.model_copy(update={"saved_and_read_back": True})
            except _SAVE_ERRORS as exc:
                save_error = f"save-failed:{type(exc).__name__}:{exc}"[:200]
                facts = facts.model_copy(update={"save_failed": True})
            word = decide_lane_folder(facts)
        state = EnumLaneFolderState.KEPT
        reason = ""
        if word is EnumLaneFolderWord.REMOVE:
            state = EnumLaneFolderState.PLANNED
            if request.remove:
                state = self._remove(request, reading)
                if state is EnumLaneFolderState.PARTLY_REMOVED:
                    reason = "partly-removed"
                elif state is EnumLaneFolderState.KEPT:
                    reason = "remove-failed"
        else:
            reason = save_error or self._reason(facts, reading, missing)
        return self._outcome(
            request,
            reading,
            word,
            state,
            reason=reason,
            saved_path=saved_path,
            saved_digest=saved_digest,
        )

    def _facts(
        self,
        request: ModelLaneFolderRequest,
        reading: _Reading,
        settings_complete: bool,
    ) -> ModelLaneFolderFacts:
        cwds = self._live_cwds()
        return ModelLaneFolderFacts(
            kind=reading.kind,
            readable=reading.readable,
            settings_complete=settings_complete,
            live_process_inside=None
            if cwds is None
            else _inside(cwds, Path(request.path)),
            held_by_other=request.held_by_other,
            unsent_ledger_rows=reading.unsent_rows,
            secret_files=reading.secrets,
            secret_in_commits=reading.secret_in_commits,
            secrets_leave_with_folder=request.settings.secret_action == "remove",
            save_failed=False,
            unsaved_bytes=reading.size,
            save_max_bytes=request.settings.save_max_bytes,
            changed=reading.changed,
            untracked=reading.untracked,
            unpushed=reading.unpushed,
            unsaved_files=reading.unsaved_files,
            saved_and_read_back=False,
        )

    def _save(
        self, request: ModelLaneFolderRequest, reading: _Reading
    ) -> tuple[str, str]:
        """(path, sha256) of a saved copy that was read back against the folder as it is now."""
        saved_dir = Path(request.settings.saved_dir or "").expanduser()
        if not saved_dir.is_absolute():
            raise OSError("the saved folder is not an absolute path")
        resolved = saved_dir.resolve()
        for forbidden in (request.path, *request.forbidden_save_roots):
            if resolved.is_relative_to(Path(forbidden).resolve()):
                raise OSError("the saved folder lies inside a folder that is removed")
        folder = Path(request.path)
        copy = _SavedCopy(folder, reading, request.settings.save_max_bytes or 0)
        target = copy.target(saved_dir, request.run, request.role)
        copy.write(target)
        copy.read_back(target)
        again = _FolderReader(folder, request.settings).read()
        if not again.readable or again.signature() != reading.signature():
            raise OSError("the folder changed while it was saved")
        return str(target), _digest(target)

    def _remove(
        self, request: ModelLaneFolderRequest, reading: _Reading
    ) -> EnumLaneFolderState:
        folder = Path(request.path)
        before = _file_count(folder)
        if reading.kind is EnumLaneFolderKind.LINKED_TREE:
            self._closeout.handle(
                ModelLaneCloseoutRequest(
                    correlation_id=request.correlation_id,
                    lane=request.lane,
                    tree=request.path,
                    tag=f"{request.lane}-{request.role}",
                    work_preserved=True,
                )
            )
        else:
            shutil.rmtree(folder, ignore_errors=True)
        if not os.path.lexists(folder):
            return EnumLaneFolderState.REMOVED
        if _file_count(folder) < before:
            return EnumLaneFolderState.PARTLY_REMOVED
        return EnumLaneFolderState.KEPT

    @staticmethod
    def _reason(
        facts: ModelLaneFolderFacts, reading: _Reading, missing: list[str]
    ) -> str:
        """Name the first fact that holds the folder; it words the record and chooses nothing."""
        named = (
            (bool(missing), f"setting-missing:{','.join(missing)}"),
            (facts.live_process_inside is not False, "live-process-inside"),
            (not facts.readable, reading.why),
            (facts.kind is EnumLaneFolderKind.STANDALONE_CLONE, "standalone-clone"),
            (facts.held_by_other, "another-folder-of-the-lane-is-kept"),
            (facts.unsent_ledger_rows, "unsent-ledger-rows"),
            (facts.secret_in_commits, "secret-named-file"),
            (
                facts.secret_files > 0 and not facts.secrets_leave_with_folder,
                "secret-named-file",
            ),
            (reading.too_large, "over-the-declared-size"),
        )
        return next((text for holds, text in named if holds), "not-read")

    @staticmethod
    def _outcome(
        request: ModelLaneFolderRequest,
        reading: _Reading,
        word: EnumLaneFolderWord,
        state: EnumLaneFolderState,
        *,
        reason: str = "",
        saved_path: str = "",
        saved_digest: str = "",
    ) -> ModelLaneCloseoutFolderOutcome:
        return ModelLaneCloseoutFolderOutcome(
            role=request.role,
            path=request.path,
            kind=reading.kind,
            word=word,
            state=state,
            readable=reading.readable,
            changed=reading.changed,
            untracked=reading.untracked,
            unpushed=reading.unpushed,
            unsaved_files=reading.unsaved_files,
            throwaway_files=reading.throwaway,
            secret_files=reading.secrets,
            saved_path=saved_path,
            saved_digest=saved_digest,
            reason=reason,
        )

    def _write_record(self, records: Path, record: ModelLaneCloseoutRecord) -> None:
        records.mkdir(parents=True, exist_ok=True)
        path = records / f"{record.run}.json"
        held = path.with_suffix(".json.tmp")
        held.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
        held.replace(path)
