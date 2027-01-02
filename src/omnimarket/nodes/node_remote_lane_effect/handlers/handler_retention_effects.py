# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The readings, the archive and the removal of an ended run folder.

Standard library only: inlined into the host program. Every verdict is
``HandlerRetentionDecision``'s; this handler reads the host, keeps the archive and,
as its last act, removes the run folder. A reading that fails is ``None``, which
the decision answers with a keep.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections import Counter
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from ..models.model_retention_readings import (
    EndedRun,
    LedgerRow,
    ReadingState,
    RetentionAnswer,
    RunFindings,
)
from ..protocols.protocol_retention_decision import ProtocolRetentionDecision
from .retention_artifacts import _closeout_files
from .retention_tree_safety import _inside

_MEMORY_FILESYSTEMS = ("tmpfs", "ramfs", "devtmpfs")
_TAG = b"ONEX_LANE_GUARD="
_KEPT_WORD = re.compile(r"worktree=(?:pinned-)?kept:([^|`\n]+)")
# The variables git itself lists as pointing a command at another repository
# (git rev-parse --local-env-vars), each removed before a repository is read.
_REPOSITORY_VARIABLES = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX",
    "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR",
)
_FAILURES = (OSError, ValueError, subprocess.SubprocessError)


def _section(holder: dict[str, object], key: str) -> dict[str, object]:
    value = holder.get(key)
    return value if isinstance(value, dict) else {}


def _listed(holder: dict[str, object], key: str) -> list[Any]:
    value = holder.get(key)
    return value if isinstance(value, list) else []


def _kept_paths(text: str) -> list[str]:
    """Both readings of each kept cell: with and without its trailing reason."""
    paths: list[str] = []
    for found in _KEPT_WORD.findall(text):
        value = found.strip()
        paths.append(value)
        if ":" in value:
            paths.append(value.rsplit(":", 1)[0])
    return paths


def _ledger_rows(text: str) -> tuple[LedgerRow, ...]:
    rows: list[LedgerRow] = []
    for line in text.splitlines():
        parts = [cell.strip() for cell in line.split(" | ")]
        if len(parts) < 3 or parts[1] not in ("CLAIM", "TERMINAL"):
            continue
        cells = dict(cell.split("=", 1) for cell in parts[2:] if "=" in cell)
        rows.append(
            LedgerRow(
                parts[0],
                parts[1],
                cells.get("lane", ""),
                cells.get("run", ""),
                cells.get("closes-CLAIM", ""),
            )
        )
    return tuple(rows)


def _within(path: str, folders: tuple[str, ...]) -> bool:
    return any(path == folder or path.startswith(folder + "/") for folder in folders)


def _stamp_of(info: os.stat_result) -> str:
    """What changes when an entry is rewritten, without reading its content.

    The change time cannot be set back, but a new hard link to a shared cache
    file moves it too, so it counts only for a file with one name.
    """
    changed = info.st_ctime_ns if info.st_nlink == 1 else 0
    return f"{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{changed}"


def _look_of(path: Path) -> tuple[int, int, int, int, int]:
    """Kind, inode, size, modification and change time, without reading or following.

    The change time counts for every file here, also one with two names: an
    archived file is no shared cache file, so a change of it keeps the folder.
    """
    info = os.lstat(path)
    return (
        stat.S_IFMT(info.st_mode),
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _digest_of(path: Path) -> str:
    """The digest of a file's raw bytes, or of a link's own target text."""
    if path.is_symlink():
        return "link:" + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _blob_id(path: Path, length: int) -> str:
    """The Git blob id of the raw bytes, without filters or line-end rules."""
    digest = hashlib.sha256() if length == 64 else hashlib.sha1(usedforsecurity=False)
    if path.is_symlink():
        data = os.fsencode(os.readlink(path))
        digest.update(b"blob %d\0" % len(data) + data)
        return digest.hexdigest()
    digest.update(b"blob %d\0" % os.lstat(path).st_size)
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _sync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _raise(error: OSError) -> None:
    raise error


def _files_below(folder: Path) -> list[str]:
    """Every file and link below ``folder``; an unreadable folder is an error."""
    names: list[str] = []
    for directory, folders, files in os.walk(folder, onerror=_raise):
        links = [n for n in folders if Path(directory, n).is_symlink()]
        names.extend(
            os.path.relpath(Path(directory, name), folder) for name in files + links
        )
    return sorted(names)


def _mount_table() -> list[tuple[str, str]]:
    with open("/proc/self/mountinfo", "rb") as handle:
        data = handle.read()
    mounts: list[tuple[str, str]] = []
    for line in data.splitlines():
        before, _, after = line.partition(b" - ")
        point = re.sub(
            rb"\\([0-7]{3})",
            lambda found: bytes([int(found[1], 8)]),
            before.split()[4],
        )
        mounts.append((os.fsdecode(point), os.fsdecode(after.split()[0])))
    return mounts


def _in_memory(path: Path, mounts: list[tuple[str, str]] | None) -> bool | None:
    if mounts is None:
        return None
    target, best, kind = str(path), -1, None
    for point, filesystem in mounts:
        if (point == "/" or target == point or target.startswith(point + "/")) and len(
            point
        ) >= best:
            best, kind = len(point), filesystem
    return None if kind is None else kind in _MEMORY_FILESYSTEMS


def _start_time(base: str) -> tuple[str, str]:
    """State and start time of one process, from its stat line."""
    with open(base + "stat", "rb") as handle:
        fields = handle.read().rpartition(b")")[2].split()
    return fields[0].decode(), fields[19].decode()


def _read_process(
    base: str,
    paths: tuple[str, ...],
    inside_word: re.Pattern[bytes],
    tag_word: re.Pattern[bytes],
) -> dict[str, Any] | None:
    """One process, part by part. ``None``: it ended or is only a zombie."""
    try:
        own = os.stat(base).st_uid == os.getuid()
        state, began = _start_time(base)
    except (FileNotFoundError, ProcessLookupError):
        return None
    if state == "Z":
        return None
    failed: dict[str, OSError] = {}
    data: dict[str, bytes] = {}
    targets: list[str] = []

    def attempt(part: str, read: Callable[[], None]) -> None:
        try:
            read()
        except (FileNotFoundError, ProcessLookupError):
            pass  # a part that is not there; an ended process is told below
        except OSError as error:
            failed[part] = error

    def link(part: str) -> None:
        targets.append(os.readlink(base + part).removesuffix(" (deleted)"))

    def descriptors() -> None:
        for descriptor in os.listdir(base + "fd"):
            attempt("fd", partial(link, "fd/" + descriptor))

    def content(part: str) -> None:
        with open(base + part, "rb") as handle:
            data[part] = handle.read()

    attempt("cwd", lambda: link("cwd"))
    attempt("exe", lambda: link("exe"))
    attempt("fd", descriptors)
    for name in ("maps", "environ", "cmdline", "comm", "cgroup"):
        attempt(name, partial(content, name))
    for line in data.get("maps", b"").splitlines():
        cells = line.split(None, 5)
        if len(cells) == 6:
            targets.append(os.fsdecode(cells[5]))
    words = data.get("environ", b"") + b"\0" + data.get("cmdline", b"")
    try:
        same = _start_time(base)[1] == began
    except (FileNotFoundError, ProcessLookupError):
        return None
    cgroup = None
    for line in data.get("cgroup", b"").splitlines():
        if line.startswith(b"0::"):
            cgroup = os.fsdecode(line[3:])
    program = data.get("comm")
    return {
        "own": own,
        "failed": bool(failed),
        "only_refusals": all(isinstance(e, PermissionError) for e in failed.values()),
        "command_line_read": "cmdline" in data,
        "names_run": any(_within(target, paths) for target in targets)
        or bool(inside_word.search(words)),
        "tagged": bool(tag_word.search(words)),
        "same_process": same,
        "cgroup": cgroup,
        "program": None
        if program is None
        else os.fsdecode(program.removesuffix(b"\n")),
    }


def _run_bytes(argv: list[str], seconds: float | None) -> bytes:
    """One read-only command of the host; a nonzero exit or a hang is an error."""
    return subprocess.run(argv, capture_output=True, check=True, timeout=seconds).stdout


def _git_bytes(seconds: float | None, tree: Path, *args: str) -> bytes:
    # A remote engine may export its own GIT_DIR/WORK_TREE/INDEX_FILE. Read the
    # candidate repository, never that engine's checkout; do not refresh its index.
    # Replacement objects are off: ancestry and bundles are read in the real graph.
    argv = ["env"]
    for name in _REPOSITORY_VARIABLES:
        argv += ["-u", name]
    argv += [
        "GIT_OPTIONAL_LOCKS=0",
        "GIT_TERMINAL_PROMPT=0",
        "GIT_NO_LAZY_FETCH=1",
        "GIT_NO_REPLACE_OBJECTS=1",
    ]
    return _run_bytes([*argv, "git", "-C", str(tree), *args], seconds)


def _git(seconds: float | None, tree: Path, *args: str) -> str:
    return os.fsdecode(_git_bytes(seconds, tree, *args)).strip()


def _seconds(request: EndedRun) -> float | None:
    """How long one command may take, as the contract declares it."""
    value = request.declared.get("command_timeout_seconds")
    return value if isinstance(value, int | float) else None


class HandlerRetentionEffects:
    """Every effect around the removal of an ended run folder."""

    @classmethod
    def handle(
        cls, request: EndedRun, decide: type[ProtocolRetentionDecision]
    ) -> RetentionAnswer:
        """Read, archive, read again, and remove only on the decision's word."""
        root = Path(request.root)
        run = root / "runs" / request.run
        ctx = root / "runs" / (request.run + ".ctx")
        archive = root / "reports" / request.lane / request.run
        note = archive.parent / (request.run + ".removal-begun")
        if os.path.lexists(note):
            # A removal began before: this run is never taken up again.
            reason = "remainder" if os.path.lexists(run) else "folder-gone"
            return cls._answer(request, archive, ctx, reason, {})
        try:
            reason, seen = cls._judge(decide, request, run, ctx, archive)
        except (OSError, ValueError) as error:
            # Another request can take the folder or the archive's name while
            # this one works; any other failure is this request's own.
            reason, seen = cls._taken(run, note), {}
            if (
                not reason
                and isinstance(error, OSError)
                and error.errno in (errno.ENOTEMPTY, errno.EEXIST)
                and os.path.lexists(archive)
            ):
                reason = "another-request-removing"
            if not reason:
                raise
        if reason:
            reason = cls._taken(run, note) or reason
            return cls._answer(request, archive, ctx, reason, seen)
        try:
            descriptor = os.open(note, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            reason = cls._taken(run, note) or "another-request-removing"
            return cls._answer(request, archive, ctx, reason, seen)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        _sync(note.parent)
        _inside(root, run)
        answer = cls._answer(request, archive, ctx, "", seen)
        shutil.rmtree(run)
        return answer._replace(removed=[run.name])

    @classmethod
    def _judge(
        cls,
        decide: type[ProtocolRetentionDecision],
        request: EndedRun,
        run: Path,
        ctx: Path,
        archive: Path,
    ) -> tuple[str, dict[str, Any]]:
        """Read, archive, read again. No reason means the folder may go."""
        root = Path(request.root)
        first = cls._pass(decide, request, run, ctx, archive)
        verdict = decide.handle(first["findings"])
        if not verdict.goes or not request.delete:
            return verdict.reason or "delete-disabled", first
        cls._keep_archive(request, root, archive, first)
        proven, looked = cls._prove_archive(decide, request, archive, first)
        # Read again only now: the proof takes long, and whatever entered or
        # changed the folder during it must be in the reading that is compared.
        second = cls._pass(decide, request, run, ctx, archive)
        # The second reading takes long too: look at the proven files once more.
        proven = proven or cls._look_again(archive, looked)
        recheck: str | None = None
        if first["state"] is not None and second["state"] is not None:
            recheck = decide.readings_differ(first["state"], second["state"])
        if set(second.get("needed", ())) - set(first.get("needed", ())):
            # The proven archive does not hold a commit this reading needs.
            recheck = "changed-between-readings"
        findings = second["findings"]._replace(recheck=recheck)
        verdict = decide.handle(findings)
        if verdict.goes:
            verdict = decide.handle(findings._replace(archive=proven))
        return ("" if verdict.goes else verdict.reason), second

    @classmethod
    def _taken(cls, run: Path, note: Path) -> str:
        """The reason when another request has the folder, else no reason."""
        if not os.path.lexists(run):
            return "folder-gone"
        return "another-request-removing" if os.path.lexists(note) else ""

    @classmethod
    def _answer(
        cls,
        request: EndedRun,
        archive: Path,
        ctx: Path,
        reason: str,
        seen: dict[str, Any],
    ) -> RetentionAnswer:
        kept: dict[str, str] = {}
        if reason:
            kept[request.run] = reason[:200]
        if os.path.lexists(ctx):
            kept[ctx.name] = "declared-days"
        return RetentionAnswer(
            archive=str(archive),
            removed=[],
            pruned=[],
            kept=kept,
            removed_bytes=seen.get("bytes", 0),
            file_counts=seen.get("counts", {}),
            notes=seen.get("notes", []),
            unreadable_foreign=seen.get("foreign", 0),
            let_through=seen.get("let_through", {}),
            unreadable_keeper=seen.get("keeper", ""),
        )

    # -- one pass of readings ---------------------------------------------------

    @classmethod
    def _pass(
        cls,
        decide: type[ProtocolRetentionDecision],
        request: EndedRun,
        run: Path,
        ctx: Path,
        archive: Path,
    ) -> dict[str, Any]:
        """Every question once. A reading that fails leaves its field ``None``."""
        receipt = request.receipt
        seen: dict[str, Any] = {"notes": [], "state": None}
        found: dict[str, str | None] = dict.fromkeys(RunFindings._fields)
        found.update(removal_begun="", archive="", recheck="")
        rows = _ledger_rows(request.ledger)
        claim = str(_section(receipt, "ledger").get("claim") or "")
        found["names"] = decide.names_clash(
            request.run, tuple(row.run for row in rows if row.kind == "CLAIM")
        )
        engine_ran = (
            isinstance(receipt.get("engine_rc"), int)
            and not receipt.get("setup_rc")
            and not receipt.get("setup_error")
        )
        found["engine"] = "" if engine_ran else "engine-not-shown"
        found["claim"] = decide.claim_proof(rows, claim, request.lane, request.run)

        private = common = owner = None
        try:
            private, common = cls._registration(_seconds(request), run)
        except _FAILURES:
            private = common = None
        found["start"] = cls._start(
            decide, request, ctx, private, common is not None, claim
        )
        try:
            owner = Path(
                _git(
                    _seconds(request),
                    Path(str(receipt["clone"])),
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-common-dir",
                )
            ).resolve()
            found["owner"] = "" if owner == common else "owner-differs"
            if os.path.lexists(ctx / "codex-worktree.gitlink"):
                found["owner"] = "git-link-set-aside"
        except (KeyError, *_FAILURES):
            found["owner"] = None

        head: dict[str, tuple[str, str]] = {}
        index: dict[str, tuple[str, str]] = {}
        if private is not None and common is not None:
            found["history"] = cls._history(_seconds(request), common)
            try:
                found["private_git"] = decide.private_git_state(
                    tuple(_files_below(private))
                )
            except _FAILURES:
                found["private_git"] = None
            try:
                head, index = cls._tree_and_index(_seconds(request), run)
                found["index_flags"] = cls._index_flags(_seconds(request), run)
                found["work"] = cls._work(_seconds(request), run)
            except _FAILURES:
                found["work"] = None

        walked: list[tuple[str, str]] | None = None
        try:
            walked = cls._walk(decide, request, run, head, index, found, seen)
        except _FAILURES:
            found["nested"] = found["inventory"] = None

        found["kept_word"] = cls._kept_word(request, run, ctx, seen)
        found["leaned_on"] = cls._leaned_on(request, run)
        try:
            mounts: list[tuple[str, str]] | None = _mount_table()
        except (*_FAILURES, IndexError):
            mounts = None
        paths = (str(run), str(Path(request.given_root) / "runs" / run.name))
        if mounts is not None:
            inside = any(_within(point, paths) for point, _ in mounts)
            found["mount"] = "mount-inside" if inside else ""
        cls._processes(decide, request, paths, found, seen)

        commits: tuple[str, ...] = ()
        if private is not None and common is not None:
            try:
                commits = cls._commits(
                    _seconds(request), run, private, common, request.run
                )
                seen["tip"] = cls._tip(decide, request, common)
                seen["needed"] = tuple(
                    commit
                    for commit in commits
                    if not cls._vouched(_seconds(request), common, commit, seen["tip"])
                )
                shallow = _git(
                    _seconds(request), common, "rev-parse", "--is-shallow-repository"
                )
                found["commits"] = "" if shallow == "false" else "commits-not-safe"
            except _FAILURES:
                found["commits"] = "commits-not-safe"
        seen["common"] = common

        existing = next(p for p in (archive, *archive.parents) if p.exists())
        place = [
            None if p is None else _in_memory(p.resolve(), mounts)
            for p in (run, owner, private, existing)
        ]
        found["archive"] = decide.archive_place(*place)
        if place[3]:
            seen["notes"].append("archive-in-memory")

        if walked is not None:
            try:
                sources = cls._sources(request, run, ctx, walked)
                info = os.lstat(run)
                seen["sources"] = sources
                seen["state"] = ReadingState(
                    identity=(info.st_dev, info.st_ino),
                    entries=tuple(walked),
                    commits=commits,
                    sources=tuple(
                        (name, _digest_of(path))
                        for name, path in sorted(sources.items())
                    ),
                )
            except OSError:
                found["inventory"] = None
        seen["findings"] = RunFindings(**found)
        return seen

    @classmethod
    def _registration(
        cls, seconds: float | None, run: Path
    ) -> tuple[Path | None, Path | None]:
        """The private Git folder of ``run``; the common folder only when registered."""
        link = run / ".git"
        if link.is_symlink() or not link.is_file():
            return None, None
        private = Path(_git(seconds, run, "rev-parse", "--absolute-git-dir")).resolve()
        common = Path(
            _git(
                seconds, run, "rev-parse", "--path-format=absolute", "--git-common-dir"
            )
        ).resolve()
        registered = Path((private / "gitdir").read_text().strip()).resolve()
        if private.parent != common / "worktrees" or registered != link.resolve():
            return private, None
        return private, common

    @classmethod
    def _start(
        cls,
        decide: type[ProtocolRetentionDecision],
        request: EndedRun,
        ctx: Path,
        private: Path | None,
        linked: bool,
        claim: str,
    ) -> str:
        def stamp(path: Path | None) -> int | None:
            if path is None:
                return None
            try:
                with open(path, "rb"):
                    return os.stat(path).st_mtime_ns
            except OSError:
                return None

        copy_rows: list[LedgerRow] = []
        holder: Path | None = None
        try:
            for path in sorted((ctx / "ledger").iterdir()):
                rows = _ledger_rows(path.read_text(errors="surrogateescape"))
                claims = [row for row in rows if row.kind == "CLAIM"]
                copy_rows.extend(claims)
                if holder is None and any(row.run == request.run for row in claims):
                    holder = path
        except OSError:
            holder = None
        return decide.start_proof(
            linked,
            stamp(private / "gitdir" if private else None),
            stamp(ctx / "prompt.txt"),
            stamp(holder),
            stamp(ctx / "run.rc"),
            tuple(copy_rows),
            claim,
            request.lane,
            request.run,
        )

    @classmethod
    def _history(cls, seconds: float | None, common: Path) -> str | None:
        try:
            replaced = _git(seconds, common, "for-each-ref", "refs/replace")
            grafts = common / "info" / "grafts"
            grafted = grafts.exists() and grafts.read_bytes().strip()
            return "history-substituted" if replaced or grafted else ""
        except _FAILURES:
            return None

    @classmethod
    def _tree_and_index(
        cls, seconds: float | None, run: Path
    ) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
        def entries(output: bytes, oid_at: int) -> dict[str, tuple[str, str]]:
            listed: dict[str, tuple[str, str]] = {}
            for record in output.split(b"\0"):
                if record:
                    meta, _, name = record.partition(b"\t")
                    cells = meta.split()
                    listed[os.fsdecode(name)] = (
                        cells[0].decode(),
                        cells[oid_at].decode(),
                    )
            return listed

        head = entries(
            _git_bytes(seconds, run, "ls-tree", "-r", "-z", "--full-tree", "HEAD"), 2
        )
        index = entries(_git_bytes(seconds, run, "ls-files", "-s", "-z"), 1)
        # An ignored file that cannot be listed keeps the folder.
        _git_bytes(
            seconds,
            run,
            "ls-files",
            "--others",
            "--ignored",
            "--exclude-standard",
            "-z",
        )
        return head, index

    @classmethod
    def _index_flags(cls, seconds: float | None, run: Path) -> str:
        for record in _git_bytes(seconds, run, "ls-files", "-v", "-z").split(b"\0"):
            tag = record[:1]
            if tag == b"S" or tag.islower():
                return "hidden-index-flags"
        return ""

    @classmethod
    def _work(cls, seconds: float | None, run: Path) -> str:
        if _git(
            seconds,
            run,
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--ignore-submodules=none",
        ):
            return "uncommitted-changes"
        if (
            _git(seconds, run, "rev-list", "--count", "HEAD", "--not", "--remotes")
            != "0"
        ):
            return "unpushed-commits"
        return ""

    @classmethod
    def _walk(
        cls,
        decide: type[ProtocolRetentionDecision],
        request: EndedRun,
        run: Path,
        head: dict[str, tuple[str, str]],
        index: dict[str, tuple[str, str]],
        found: dict[str, str | None],
        seen: dict[str, Any],
    ) -> list[tuple[str, str]]:
        """Every entry below the run folder that is no folder, each in one class."""
        declared = _listed(request.declared, "disposable_folder_names")
        disposable: set[str] = set()
        walked: list[tuple[str, str]] = []
        counts: Counter[str] = Counter()
        nested = unlisted = False
        total = 0
        for directory, folders, files in os.walk(run, onerror=_raise):
            here = Path(directory)
            relative = "" if here == run else os.path.relpath(here, run)
            inside = relative in disposable
            if relative and ".git" in folders + files:
                nested = True
            if relative and "HEAD" in files and {"objects", "refs"} <= set(folders):
                nested = True
            links = [name for name in folders if (here / name).is_symlink()]
            for name in folders:
                child = here / name
                if name not in links and (
                    inside or cls._disposable(decide, child, name, declared)
                ):
                    disposable.add(os.path.relpath(child, run))
            for name in sorted(files + links):
                path = here / name
                relpath = os.path.relpath(path, run)
                info = os.lstat(path)
                mode = info.st_mode
                ordinary = stat.S_ISREG(mode) or stat.S_ISLNK(mode)
                matches = False
                if ordinary and relpath in head:
                    wanted, oid = head[relpath]
                    actual = "100755" if mode & stat.S_IXUSR else "100644"
                    if stat.S_ISLNK(mode):
                        actual = "120000"
                    matches = wanted == actual and _blob_id(path, len(oid)) == oid
                kind = decide.classify_entry(
                    relpath,
                    ordinary,
                    inside,
                    relpath in head or relpath in index,
                    matches,
                )
                value = kind
                if kind == "archived":
                    value = kind + ":" + _digest_of(path)
                elif kind == "head":
                    value = kind + ":" + head[relpath][1]
                else:
                    value = kind + ":" + _stamp_of(info)
                unlisted = unlisted or kind == "keep"
                counts[kind] += 1
                total += info.st_size
                walked.append((relpath, value))
        for relpath, (mode_text, _) in index.items():
            gitlink = run / relpath
            if mode_text == "160000" and gitlink.is_dir() and any(gitlink.iterdir()):
                nested = True
        found["nested"] = "nested-repository" if nested else ""
        found["inventory"] = "unlisted-entry-kind" if unlisted else ""
        seen["counts"] = {**counts, "walked": len(walked)}
        seen["bytes"] = total
        return sorted(walked)

    @classmethod
    def _disposable(
        cls,
        decide: type[ProtocolRetentionDecision],
        folder: Path,
        name: str,
        declared: list[Any],
    ) -> bool:
        venv = (folder / "pyvenv.cfg").is_file()
        ignore = folder / ".gitignore"
        patterns: list[bytes] = []
        if ignore.is_file() and not ignore.is_symlink():
            patterns = [
                line.strip()
                for line in ignore.read_bytes().splitlines()
                if line.strip() and not line.startswith(b"#")
            ]
        marked = decide.is_disposable_folder(
            name, venv, patterns == [b"*"], (folder / "CACHEDIR.TAG").is_file()
        )
        # A cache name counts only while the contract still lists it.
        return marked and (venv or name in declared)

    @classmethod
    def _sources(
        cls,
        request: EndedRun,
        run: Path,
        ctx: Path,
        walked: list[tuple[str, str]],
    ) -> dict[str, Path]:
        root = Path(request.root)
        paths = {Path(p) for p in request.references}
        paths |= _closeout_files(ctx, [run, ctx])
        sources: dict[str, Path] = {}
        for path in sorted(paths):
            relative = _inside(root, path)
            if not path.is_file():
                raise ValueError(f"missing artifact: {relative}")
            sources[str(relative)] = path
        for relpath, value in walked:
            if value.startswith("archived"):
                path = run / relpath
                sources[str(path.relative_to(root))] = path
        return sources

    @classmethod
    def _kept_word(
        cls,
        request: EndedRun,
        run: Path,
        ctx: Path,
        seen: dict[str, Any],
    ) -> str | None:
        receipt = request.receipt
        if receipt.get("closeout_error"):
            return "closeout-error"
        words = list(request.kept_words)
        rows = receipt.get("closeout")
        if rows is None:
            seen["notes"].append("closeout-absent")
            rows = []
        if not isinstance(rows, list):
            return None
        for row in rows:
            if not isinstance(row, dict) or row.get("rc") != 0:
                return "closeout-row-failed"
            words.extend(_kept_paths(str(row.get("cell", ""))))
        try:
            for path in sorted((ctx / "ledger").iterdir()):
                words.extend(_kept_paths(path.read_text(errors="surrogateescape")))
            outbox = ctx / "ledger-outbox.rows"
            if os.path.lexists(outbox):
                words.extend(_kept_paths(outbox.read_text(errors="surrogateescape")))
            if any(_within(str(Path(w).resolve()), (str(run),)) for w in words):
                return "kept-word"
        except _FAILURES:
            return None
        return ""

    @classmethod
    def _leaned_on(cls, request: EndedRun, run: Path) -> str | None:
        """Whether a tree of this lane elsewhere reads through the run folder."""
        root = str(Path(request.root))
        clone = str(request.receipt.get("clone") or "")
        # A canonical clone sits directly under the registry that owns it.
        registry = str(Path(clone).parent) if clone else ""
        try:
            if not registry or not Path(registry).is_dir():
                return None
            lane_folder = Path(registry, "omni_worktrees", request.lane)
            candidates: set[Path] = set()
            if os.path.lexists(lane_folder):
                candidates = set(lane_folder.iterdir())
            repositories = {
                p for p in Path(registry).iterdir() if (p / ".git").is_dir()
            }
            if clone:
                repositories.add(Path(clone))
            for repository in sorted(repositories):
                listing = _git_bytes(
                    _seconds(request),
                    repository,
                    "worktree",
                    "list",
                    "--porcelain",
                    "-z",
                )
                for record in listing.split(b"\0"):
                    if record.startswith(b"worktree "):
                        tree = Path(os.fsdecode(record[9:]))
                        if request.lane in str(tree) and not _within(
                            str(tree), (root,)
                        ):
                            candidates.add(tree)
            for tree in sorted(candidates):
                if os.path.lexists(tree) and cls._leans(tree, (str(run),)):
                    return "leaned-on"
        except _FAILURES:
            return None
        return ""

    @classmethod
    def _leans(cls, tree: Path, folders: tuple[str, ...]) -> bool:
        def into(path: Path) -> bool:
            return _within(os.path.realpath(path), folders)

        def linked(here: Path, entries: list[str]) -> bool:
            return any((here / n).is_symlink() and into(here / n) for n in entries)

        if into(tree):
            return True
        for directory, names, files in os.walk(tree, onerror=_raise):
            here = Path(directory)
            if linked(here, names + files):
                return True
            stores: list[Path] = []
            if ".git" in files:
                text = (here / ".git").read_text().strip()
                stores.append((here / text.removeprefix("gitdir: ")).resolve())
                common = stores[0] / "commondir"
                if common.is_file():
                    stores.append((stores[0] / common.read_text().strip()).resolve())
            if ".git" in names:
                stores.append(here / ".git")
                names.remove(".git")
            for store in stores:
                if into(store):
                    return True
                alternates = store / "objects" / "info" / "alternates"
                if alternates.is_file() and any(
                    into(store / "objects" / line)
                    for line in alternates.read_text().splitlines()
                    if line
                ):
                    return True
                if any(
                    linked(Path(below), folders + held)
                    for below, folders, held in os.walk(store, onerror=_raise)
                ):
                    return True
        return False

    # -- processes and the job's unit -------------------------------------------

    @classmethod
    def _processes(
        cls,
        decide: type[ProtocolRetentionDecision],
        request: EndedRun,
        paths: tuple[str, ...],
        found: dict[str, str | None],
        seen: dict[str, Any],
    ) -> None:
        unit = str(_section(request.receipt, "guard").get("unit") or "")
        inside_word = re.compile(
            b"(?:"
            + b"|".join(re.escape(os.fsencode(p)) for p in paths)
            + rb")(?![A-Za-z0-9_.-])"
        )
        tag_word = re.compile(
            _TAG + re.escape(os.fsencode(unit)) + rb"(?![A-Za-z0-9_.-])"
        )
        listed = tuple(
            (str(e["program"]), str(e["cgroup_form"]))
            for e in _listed(request.declared, "unreadable_own_programs")
        )
        in_use = keeper = ""
        tagged = unreadable = foreign = 0
        let_through: Counter[str] = Counter()
        try:
            for name in os.listdir("/proc"):
                if not name.isdigit() or int(name) == os.getpid():
                    continue
                one = _read_process(f"/proc/{name}/", paths, inside_word, tag_word)
                if one is None:
                    continue
                if one["names_run"]:
                    in_use = "process-inside"
                tagged += bool(one["tagged"])
                if not one["failed"]:
                    continue
                if not one["own"]:
                    foreign += 1
                    continue
                program, cgroup = one["program"], one["cgroup"]
                form = ""
                if cgroup is not None:
                    form = decide.cgroup_form(cgroup, os.getuid())
                clean = form == "login-server-container" and cls._container_clean(
                    decide, request, str(cgroup), paths[0]
                )
                admitted = decide.admits_unreadable(
                    program,
                    cgroup,
                    form,
                    listed,
                    one["only_refusals"],
                    one["command_line_read"],
                    one["names_run"],
                    one["tagged"],
                    one["same_process"],
                    unit,
                    clean,
                )
                if admitted:
                    let_through[admitted] += 1
                else:
                    unreadable += 1
                    keeper = f"{program or '?'} {form or str(cgroup)[-160:]}"
        except _FAILURES:
            found["process"] = None
            found["stop"] = cls._stop(decide, request, unit, None, 0)
            return
        found["process"] = in_use or ("process-unreadable" if unreadable else "")
        found["stop"] = cls._stop(decide, request, unit, tagged, unreadable)
        seen.update(foreign=foreign, let_through=dict(let_through), keeper=keeper)

    @classmethod
    def _container_clean(
        cls,
        decide: type[ProtocolRetentionDecision],
        request: EndedRun,
        cgroup: str,
        run: str,
    ) -> bool:
        container = cgroup.rsplit("/docker-", 1)[-1].removesuffix(".scope")
        answer: dict[str, object] | None = None
        sources: tuple[str | None, ...] | None = None
        try:
            answer = cls._inspection(decide, request, container)
            mounts = answer.get("Mounts") if answer else None
            if isinstance(mounts, list):
                resolved: list[str | None] = []
                for mount in mounts:
                    try:
                        source = Path(mount["Source"])
                        resolved.append(str(source.resolve(strict=True)))
                    except (KeyError, TypeError, *_FAILURES):
                        resolved.append(None)
                sources = tuple(resolved)
        except (IndexError, KeyError, TypeError, AttributeError, *_FAILURES):
            answer = None
        return decide.login_server_clean(
            container,
            answer,
            str(request.declared.get("login_server_image") or ""),
            sources,
            run,
        )

    @classmethod
    def _inspection(
        cls,
        decide: type[ProtocolRetentionDecision],
        request: EndedRun,
        container: str,
    ) -> dict[str, object] | None:
        """Ask the docker node of the host's own installed copy for one container.

        This program imports no package on the host, and docker calls live in
        their own node. A host without the copy, or with one that does not know
        the read, gives no answer.
        """
        clone = str(request.receipt.get("clone") or "")
        if not os.path.isabs(clone):
            return None
        python = Path(clone).parent / "omnimarket" / ".venv" / "bin" / "python"
        said = _run_bytes(
            [
                str(python),
                "-I",
                "-B",
                "-m",
                "omnimarket.nodes.node_docker_engine_effect",
                "inspect-container",
                container,
            ],
            _seconds(request),
        )
        return decide.inspect_answer(said)

    @classmethod
    def _stop(
        cls,
        decide: type[ProtocolRetentionDecision],
        request: EndedRun,
        unit: str,
        tagged: int | None,
        unreadable: int,
    ) -> str:
        """Ask the host itself about the unit, as a scope and as a service."""
        ended = _section(request.receipt, "guard").get("end") is not None
        # The user manager of this account, whether or not this shell names it.
        runtime = f"XDG_RUNTIME_DIR=/run/user/{os.getuid()}"
        forms: tuple[str, ...] = (unit,)
        if not unit.endswith((".scope", ".service")):
            forms = (unit + ".scope", unit + ".service")
        said = ""
        for form in forms:
            state: dict[str, str] = {}
            processes: int | None = None
            try:
                if unit:
                    command = ["env", runtime, "systemctl", "--user", "show", form]
                    for wanted in ("LoadState", "ActiveState", "ControlGroup"):
                        command += ["-p", wanted]
                    output = _run_bytes(command, _seconds(request)).decode()
                    state = dict(
                        line.split("=", 1)
                        for line in output.splitlines()
                        if "=" in line
                    )
                processes = cls._group_processes(state.get("ControlGroup", ""))
            except _FAILURES:
                processes = None
            said = said or decide.stop_proof(
                state.get("LoadState"),
                state.get("ActiveState"),
                processes,
                tagged,
                unreadable,
                ended,
            )
        return said

    @classmethod
    def _group_processes(cls, group: str) -> int:
        folder = Path("/sys/fs/cgroup" + group)
        if not group or not folder.exists():
            return 0
        return sum(
            len(Path(directory, "cgroup.procs").read_text().split())
            for directory, _, _ in os.walk(folder, onerror=_raise)
        )

    # -- commits and the archive ------------------------------------------------

    @classmethod
    def _commits(
        cls, seconds: float | None, run: Path, private: Path, common: Path, run_id: str
    ) -> tuple[str, ...]:
        """Every commit the worktree names, one list, each found in the store."""
        listed = [_git(seconds, run, "rev-parse", "HEAD")]
        try:
            branch = _git(seconds, run, "symbolic-ref", "-q", "HEAD")
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:
                raise
        else:
            listed.append(_git(seconds, run, "rev-parse", branch))
        reflog = (private / "logs" / "HEAD").read_text(errors="surrogateescape")
        for line in reflog.splitlines():
            old, new = line.split()[:2]
            listed.extend(oid for oid in (old, new) if oid.strip("0"))
        for name in ("ORIG_HEAD", "FETCH_HEAD"):
            if os.path.lexists(private / name):
                text = (private / name).read_text(errors="surrogateescape")
                listed.extend(line.split()[0] for line in text.splitlines() if line)
        refs = _git(
            seconds, common, "for-each-ref", "--format=%(objectname) %(refname)"
        )
        listed.extend(
            line.split()[0]
            for line in refs.splitlines()
            if line.endswith("/out-" + run_id)
        )
        return tuple(
            sorted(
                {
                    _git(
                        seconds,
                        common,
                        "rev-parse",
                        "--verify",
                        "-q",
                        oid + "^{commit}",
                    )
                    for oid in listed
                }
            )
        )

    @classmethod
    def _tip(
        cls, decide: type[ProtocolRetentionDecision], request: EndedRun, common: Path
    ) -> str | None:
        """The default branch's tip as its home says it now, or ``None``."""
        repo = _section(request.receipt, "repo").get("repo")
        if not request.owner or not repo:
            return None
        branch: str | None = None
        tip: str | None = None
        home = str(request.declared.get("repository_address") or "")
        if not home:
            return None
        address = home.format(owner=request.owner, repo=repo)
        try:
            answer = _git(
                _seconds(request),
                Path(request.root),
                "ls-remote",
                "--symref",
                address,
                "HEAD",
            )
            for line in answer.splitlines():
                value, _, name = line.partition("\t")
                if name == "HEAD" and value.startswith("ref: refs/heads/"):
                    branch = value.removeprefix("ref: refs/heads/")
                elif name == "HEAD":
                    tip = value
        except _FAILURES:
            branch = tip = None
        present = False
        if tip:
            try:
                _git(_seconds(request), common, "cat-file", "-e", tip + "^{commit}")
                present = True
            except _FAILURES:
                present = False
        protected = tuple(_listed(request.declared, "protected_branches"))
        return decide.proven_tip(branch, tip, protected, present)

    @classmethod
    def _vouched(
        cls, seconds: float | None, common: Path, commit: str, tip: str | None
    ) -> bool:
        if tip is None:
            return False
        try:
            _git(seconds, common, "merge-base", "--is-ancestor", commit, tip)
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:
                raise
            return False
        return True

    @classmethod
    def _scratch_source(
        cls, seconds: float | None, scratch: str, common: Path, tip: str | None
    ) -> Path:
        """A bare repository that borrows the owner's objects and names the tip."""
        source = Path(scratch, "source.git")
        _git(seconds, Path(scratch), "init", "--bare", "-q", str(source))
        (source / "objects" / "info" / "alternates").write_text(
            f"{common / 'objects'}\n"
        )
        if tip:
            _git(seconds, source, "update-ref", "refs/keep/tip", tip)
        return source

    @classmethod
    def _bundle(
        cls,
        seconds: float | None,
        staging: Path,
        common: Path,
        needed: tuple[str, ...],
        tip: str | None,
    ) -> None:
        """A bundle of the unvouched commits."""
        with tempfile.TemporaryDirectory(dir=staging.parent) as scratch:
            source = cls._scratch_source(seconds, scratch, common, tip)
            refs = []
            for number, commit in enumerate(needed):
                refs.append(f"refs/keep/{number}")
                _git(seconds, source, "update-ref", refs[-1], commit)
            exclude = [f"^{tip}"] if tip else []
            bundle = str(staging / "commits.bundle")
            _git(seconds, source, "bundle", "create", bundle, *refs, *exclude)

    @classmethod
    def _prove_bundle(
        cls,
        seconds: float | None,
        bundle: Path,
        common: Path,
        needed: tuple[str, ...],
        tip: str | None,
    ) -> None:
        """Every needed commit comes back from the tip and the bundle elsewhere."""
        with tempfile.TemporaryDirectory(dir=bundle.parent.parent) as scratch:
            source = cls._scratch_source(seconds, scratch, common, tip)
            proof = Path(scratch, "proof.git")
            _git(seconds, Path(scratch), "init", "--bare", "-q", str(proof))
            if tip:
                _git(
                    seconds,
                    proof,
                    "fetch",
                    "-q",
                    "--no-tags",
                    str(source),
                    "refs/keep/tip",
                )
            _git(seconds, proof, "bundle", "unbundle", str(bundle))
            for commit in needed:
                _git_bytes(seconds, proof, "rev-list", "--objects", commit)

    @classmethod
    def _records(
        cls, request: EndedRun, files: dict[str, str], bundle: Path | None
    ) -> dict[str, str]:
        """The text of each record file of an archive that holds ``files``."""
        receipt = request.receipt
        manifest: dict[str, object] = {
            "retention_version": 2,
            "lane": request.lane,
            "run_id": request.run,
            "ended_at": receipt["ended_at"],
            "files": dict(sorted(files.items())),
        }
        if bundle is not None:
            manifest["bundle_sha256"] = _digest_of(bundle)
        return {
            "receipt.json": json.dumps(receipt, indent=2) + "\n",
            "result.txt": str(receipt.get("result", "")),
            "manifest.json": json.dumps(manifest, indent=2) + "\n",
        }

    @classmethod
    def _keep_archive(
        cls,
        request: EndedRun,
        root: Path,
        archive: Path,
        reading: dict[str, Any],
    ) -> None:
        """Write the archive, synced before it gets its name; never over an old one."""
        if os.path.lexists(archive):
            # A retry must never overwrite the only copy of an earlier artifact.
            _inside(root, archive)
            return
        archive.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".retention-", dir=archive.parent))
        try:
            digests: dict[str, str] = {}
            for relative, source in reading["sources"].items():
                destination = staging / "files" / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination, follow_symlinks=False)
                digests[relative] = _digest_of(destination)
                if digests[relative] != _digest_of(source):
                    raise OSError("artifact changed during copy")
            bundle: Path | None = None
            if reading["needed"]:
                cls._bundle(
                    _seconds(request),
                    staging,
                    reading["common"],
                    reading["needed"],
                    reading["tip"],
                )
                bundle = staging / "commits.bundle"
            for name, text in cls._records(request, digests, bundle).items():
                (staging / name).write_text(text)
            for directory, _, files in os.walk(staging, topdown=False):
                for name in files:
                    path = Path(directory, name)
                    if not path.is_symlink():
                        _sync(path)
                _sync(Path(directory))
            _sync(archive.parent)
            _sync(archive.parent.parent)
            staging.rename(archive)
            _sync(archive.parent)
        finally:
            if staging.exists():
                shutil.rmtree(staging)

    @classmethod
    def _prove_archive(
        cls,
        decide: type[ProtocolRetentionDecision],
        request: EndedRun,
        archive: Path,
        reading: dict[str, Any],
    ) -> tuple[str, dict[str, tuple[int, int, int, int, int]]]:
        """Read the whole archive under its final name against this reading.

        Every file is compared by digest with what an archive of the reading
        holds, and the standing bundle gives back every commit the reading needs.
        Anything else, a failed reading too, is "archive-differs". Also answers
        how each file looked just before its digest was taken.
        """
        looked: dict[str, tuple[int, int, int, int, int]] = {}
        try:
            files = dict(reading["state"].sources)
            bundle = archive / "commits.bundle" if reading["needed"] else None
            expected = {f"files/{name}": digest for name, digest in files.items()}
            for name, text in cls._records(request, files, bundle).items():
                expected[name] = hashlib.sha256(text.encode()).hexdigest()
            if bundle is not None:
                expected[bundle.name] = _digest_of(bundle)
            found: dict[str, str] = {}
            for name in _files_below(archive):
                looked[name] = _look_of(archive / name)
                found[name] = _digest_of(archive / name)
            if decide.readings_differ(
                cls._archive_state(expected), cls._archive_state(found)
            ):
                return "archive-differs", looked
            if bundle is not None:
                cls._prove_bundle(
                    _seconds(request),
                    bundle,
                    reading["common"],
                    reading["needed"],
                    reading["tip"],
                )
        except _FAILURES:
            return "archive-differs", looked
        return "", looked

    @classmethod
    def _look_again(
        cls, archive: Path, looked: dict[str, tuple[int, int, int, int, int]]
    ) -> str:
        """ "archive-differs" unless every proven file still looks as the proof saw it.

        No digest: reading a history again takes seconds, in which a new file of
        the run folder would be lost.
        """
        try:
            for name, look in looked.items():
                if _look_of(archive / name) != look:
                    return "archive-differs"
        except _FAILURES:
            return "archive-differs"
        return ""

    @classmethod
    def _archive_state(cls, files: dict[str, str]) -> ReadingState:
        return ReadingState(
            identity=(0, 0),
            entries=tuple(sorted(files.items())),
            commits=(),
            sources=(),
        )
