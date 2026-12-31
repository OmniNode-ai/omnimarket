# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""List the folders under a host's declared parents, with their sizes and whether anything uses them.

The read writes nothing: no stamp, no record, no rename, no removal. ``unused`` rests on this one reading.

Each use source is read twice, before the folders are walked and again after, and a use found either time counts.

A reading of a use source says for itself whether it was complete, and keeps what it found before it failed. A source is
complete only when every condition below was shown in this run; anything else is "not complete", and then nothing is unused.
A unit file, receipt or process id file is read only when it is a regular file (a link to the null device holds no words).
One container command waits no longer than the host row's own container time limit.

Processes: the table's ``self`` link names the reader's own process id; the way the table is mounted was read when the table
is a mount, and no option hides other users' processes from this reader; the table was listed; every process's status line,
command line, environment, working folder, root, mappings and open files were read, or the process ended meanwhile; every
reference resolved; the time did not end.
Containers: the list of all containers, stopped ones included, was answered; one whole record per container arrived.
Unit files: at least one unit folder is declared; every declared one exists; every folder under it, linked drop-in folders included,
was listed; every unit file was read; no unit names a path through the home specifier; every reference resolved.
Lanes: at least one lane or receipt root is declared; each declared one exists and was listed; every process id file and every receipt
was read; a receipt holds a true or false ``final``.
Declared runners: the row's own words; only their resolution can fail.
"""

from __future__ import annotations

import errno
import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Protocol, cast

from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
)
from omnimarket.nodes.node_host_retention_effect.container.container_host_retention import (
    HOST_RETENTION_SERVICES,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    FilesystemUnitFiles,
    HostRetentionPorts,
    RetentionCleanupArchive,
)
from omnimarket.nodes.node_host_retention_effect.models.model_docker_container_query import (
    CONTAINER_INSPECT_ARGV,
    CONTAINER_LIST_ARGV,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_folder_read import (
    FolderResult,
    FolderScope,
    ModelHostFolderCandidate,
    ModelHostFolderInodeFact,
    ModelHostFolderParent,
    ModelHostFolderReadRequest,
    ModelHostFolderReadResult,
    ModelHostFolderScopeFacts,
    ModelHostFolderSizes,
    OutsideAlias,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetention,
    ModelHostRetentionOverlay,
    ModelRetentionBounds,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention_settings import (
    ModelHostRetentionSettingsRequest,
    RefusalError,
)
from omnimarket.nodes.node_host_retention_effect.protocols.protocol_host_retention_settings import (
    SETTINGS_PROTOCOL,
    ProtocolHostRetentionSettings,
)
from omnimarket.work_ledger_bus.bus import node_contract

_DELIMITERS = "\\x00\\s\"'=:;,()<>|&\\[\\]"
_TOKEN_SPLIT = re.compile(f"[{_DELIMITERS}]+")
_OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_ABSENT_ERRNOS = (errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG)
_UNKNOWN_CLASS = "unknown"
_NO_PARENTS_NOTE = "no parents declared: no setting is stored and the node's contract declares no parent folder"
_NODE = "node_host_retention_effect"

_Id = tuple[int, int]

if TYPE_CHECKING:
    from types import SimpleNamespace

    from omnibase_core.container import ModelONEXContainer


# --- the four decisions -------------------------------------------------------------------------------------------


def choose_parents(
    given: tuple[str, ...], declared_paths: tuple[str, ...]
) -> tuple[str, ...]:
    """Return deduplicated parent folders in first-seen order."""
    if given:
        seen: set[str] = set()
        result: list[str] = []
        for parent in given:
            if parent not in seen:
                seen.add(parent)
                result.append(parent)
        return tuple(result)
    seen = set()
    result = []
    for path in declared_paths:
        parent = os.path.dirname(path)
        if parent not in seen:
            seen.add(parent)
            result.append(parent)
    return tuple(result)


def decide_scope(facts: ModelHostFolderScopeFacts) -> FolderScope:
    """Decide whether a model host folder scope is ok, incomplete, or blocked."""
    if (
        facts.is_symlink
        or facts.holds_another_parent
        or facts.has_outside_linked_file
        or facts.has_protected_name
        or facts.has_nested_git
        or facts.has_special_entry
        or facts.has_mount_point_inside
        or facts.overlaps_archive_destination
        or facts.outside_alias in ("proven", "unresolved")
    ):
        return "blocked"
    if (
        not facts.mount_table_read
        or not facts.archive_destinations_read
        or not facts.walk_finished
    ):
        return "incomplete"
    return "ok"


def decide_result(
    use_proven: bool, every_source_read: bool, walk_finished: bool
) -> FolderResult:
    """Decide whether a folder was used, unused, or not seen."""
    if use_proven:
        return "used"
    if every_source_read and walk_finished:
        return "unused"
    return "not_seen"


def count_sizes(
    inodes: tuple[ModelHostFolderInodeFact, ...], walk_finished: bool
) -> ModelHostFolderSizes:
    """Count folder sizes from inode facts."""
    if not walk_finished:
        return ModelHostFolderSizes(
            bytes_apparent=None,
            bytes_would_come_back=None,
            outside_linked_files=None,
            outside_links_in_package_store=None,
        )
    bytes_apparent = sum(inode.size for inode in inodes if inode.kind == "file")
    bytes_would_come_back = sum(
        inode.allocated_bytes
        for inode in inodes
        if inode.kind == "directory" or inode.links_total <= inode.links_inside
    )
    outside_files = [
        inode
        for inode in inodes
        if inode.kind == "file" and inode.links_total > inode.links_inside
    ]
    outside_links_in_package_store: int | None = 0
    for inode in outside_files:
        if inode.links_under_package_store is None:
            outside_links_in_package_store = None
            break
        if outside_links_in_package_store is not None:
            outside_links_in_package_store += inode.links_under_package_store
    return ModelHostFolderSizes(
        bytes_apparent=bytes_apparent,
        bytes_would_come_back=bytes_would_come_back,
        outside_linked_files=len(outside_files),
        outside_links_in_package_store=outside_links_in_package_store,
    )


class _RefusedError(Exception):
    """A request or an overlay row this read will not act on."""


class _ProcessReading(Protocol):
    """What an injected process reading answers with."""

    @property
    def directories(self) -> list[Path]: ...
    @property
    def blobs(self) -> list[str]: ...
    @property
    def commands(self) -> list[str]: ...
    @property
    def unreadable(self) -> list[int]: ...


# --- time ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Deadline:
    """One end for the whole run; ``at`` None is no limit."""

    clock: Callable[[], float]
    at: float | None

    def spent(self) -> bool:
        return self.at is not None and self.clock() >= self.at

    def left(self) -> float | None:
        return None if self.at is None else max(0.0, self.at - self.clock())


# --- use sources --------------------------------------------------------------------------------------------------


@dataclass
class _Reading:
    """What one source named, and what of it was not read."""

    name: str
    texts: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    lanes: set[str] = field(default_factory=set)
    not_read: list[str] = field(default_factory=list)
    # A mount shows what is below its source too: a source above a folder uses that folder.
    covers_below: bool = False
    # Process readings only: which processes refused a read, and whether that is the whole count of them.
    pids_not_read: set[int] = field(default_factory=set)
    uncounted: bool = False


def _ended(entry: Path) -> bool:
    """The process is gone, or is a dead one that holds nothing."""
    try:
        line = (entry / "stat").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return True
    except OSError:
        return False
    return line.rsplit(b")", 1)[-1].split()[:1] in ([b"Z"], [b"X"])


def _parent_pid(entry: Path) -> int | None:
    try:
        line = (entry / "stat").read_bytes()
        return int(line.rsplit(b")", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return None


class _MountRecord(NamedTuple):
    device: str
    root: str
    mount_point: str
    fstype: str
    super_options: str


def _unescape(text: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), text)


def _mount_record(line: str) -> _MountRecord | None:
    """One whole record of the mount table, or None when any of its parts is not what the kernel writes."""
    fields = line.split(" ")
    if len(fields) < 10 or "-" not in fields[6:]:
        return None
    separator = fields.index("-", 6)
    tail = fields[separator + 1 :]
    if (
        len(tail) != 3
        or not tail[0]
        or not tail[2]
        or not fields[0].isdigit()
        or not fields[1].isdigit()
        or not re.fullmatch(r"\d+:\d+", fields[2])
        or not fields[3]
        or not fields[4].startswith("/")
        or not fields[5]
    ):
        return None
    return _MountRecord(
        fields[2], _unescape(fields[3]), _unescape(fields[4]), tail[0], tail[2]
    )


def _read_mount_table(proc: Path) -> tuple[list[_MountRecord], bool]:
    """Every good record, and whether the whole table was read."""
    try:
        data = (proc / "self" / "mountinfo").read_bytes()
    except OSError:
        return [], False
    *lines, rest = data.split(b"\n")
    records = [_mount_record(os.fsdecode(line)) for line in lines]
    good = [record for record in records if record is not None]
    return good, bool(lines) and not rest and len(good) == len(records)


def _table_hidden(proc: Path, records: list[_MountRecord], whole: bool) -> str:
    """Why this reader is not shown to see every user's processes; empty when it is."""
    try:
        if os.readlink(proc / "self") != str(os.getpid()):
            return "the table is not the reader's own"
    except OSError:
        return "the table has no self link"
    own = [
        record
        for record in records
        if record.fstype == "proc" and record.mount_point in (str(proc), "/proc")
    ]
    if os.path.ismount(proc) and not (own and whole):
        return "how the table is mounted was not read"
    for record in own:
        for option in record.super_options.split(","):
            key, _, value = option.partition("=")
            if key != "hidepid" or value in ("0", "off"):
                continue
            if value in ("4", "ptraceable") or os.geteuid() != 0:
                return "the table hides other users' processes"
    return ""


def _read_one_process(entry: Path, out: _Reading) -> None:
    refused: list[str] = []

    def failed(what: str, exc: OSError) -> None:
        if not (
            isinstance(exc, FileNotFoundError | ProcessLookupError) and _ended(entry)
        ):
            refused.append(what)

    for name in ("cmdline", "environ"):
        try:
            data = (entry / name).read_bytes()
        except OSError as exc:
            failed(name, exc)
            continue
        out.texts.extend(os.fsdecode(part) for part in data.split(b"\0") if part)
    for name in ("cwd", "root"):
        try:
            out.paths.append(os.readlink(entry / name).removesuffix(" (deleted)"))
        except OSError as exc:
            failed(name, exc)
    try:
        maps = (entry / "maps").read_bytes()
    except OSError as exc:
        failed("maps", exc)
    else:
        for line in maps.split(b"\n"):
            columns = line.split(None, 5)
            if len(columns) == 6 and columns[5].startswith(b"/"):
                path = os.fsdecode(columns[5]).replace("\\012", "\n")
                out.paths.append(path.removesuffix(" (deleted)"))
    try:
        descriptors = os.listdir(entry / "fd")
    except OSError as exc:
        failed("fd", exc)
    else:
        for descriptor in descriptors:
            try:
                target = os.readlink(entry / "fd" / descriptor)
            except FileNotFoundError:
                continue  # closed since it was listed
            except OSError as exc:
                failed("fd", exc)
                continue
            out.paths.append(target.removesuffix(" (deleted)"))
    if refused:
        out.not_read.append(f"process {entry.name}: {', '.join(sorted(set(refused)))}")
        out.pids_not_read.add(int(entry.name))


def _read_processes(proc: Path, deadline: _Deadline) -> _Reading:
    out = _Reading("processes")
    records, whole = _read_mount_table(proc)
    hidden = _table_hidden(proc, records, whole)
    if hidden:
        out.not_read.append(hidden)
        out.uncounted = True
    try:
        entries = [proc / name for name in os.listdir(proc) if name.isdigit()]
    except OSError:
        out.not_read.append("process table unreadable")
        out.uncounted = True
        return out
    parents = {int(entry.name): _parent_pid(entry) for entry in entries}
    own = {os.getpid()}
    grew = True
    while grew:
        children = {pid for pid, parent in parents.items() if parent in own} - own
        grew = bool(children)
        own |= children
    for entry in entries:
        pid = int(entry.name)
        if pid in own:
            continue
        if deadline.spent():
            out.not_read.append("time ended")
            out.uncounted = True
            break
        if parents[pid] is None and not _ended(entry):
            out.not_read.append(f"process {pid}: stat")
            out.pids_not_read.add(pid)
        _read_one_process(entry, out)
    return out


def _from_references(refs: _ProcessReading | None) -> _Reading:
    out = _Reading("processes")
    if refs is None:
        out.not_read.append("process table unreadable")
        out.uncounted = True
        return out
    out.texts = [*refs.blobs, *refs.commands]
    out.paths = [str(path) for path in refs.directories]
    out.not_read = [f"process {pid} refused a read" for pid in refs.unreadable]
    out.pids_not_read = set(refs.unreadable)
    return out


def _command(
    argv: list[str], deadline: _Deadline, most: float | None
) -> tuple[list[str], bool]:
    """The whole lines that arrived in time, and whether the command finished well.

    ``most`` is the row's own limit for one container command; the run's time left can only shorten it.
    """
    if deadline.spent():
        return [], False
    left = deadline.left()
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            timeout=min((t for t in (most, left) if t is not None), default=None),
            check=False,
        )
        data, well = done.stdout, done.returncode == 0
    except subprocess.TimeoutExpired as exc:
        data, well = exc.stdout or b"", False
    except OSError:
        return [], False
    *lines, rest = data.split(b"\n")
    return [os.fsdecode(line) for line in lines], well and not rest


def _read_containers(deadline: _Deadline, most: float | None = None) -> _Reading:
    out = _Reading("containers", covers_below=True)
    listing = [*CONTAINER_LIST_ARGV, "-aq", "--no-trunc"]
    ids, listed = _command(listing, deadline, most)
    if not listed:
        out.not_read.append("container list")
    if not ids:
        return out
    inspect = [*CONTAINER_INSPECT_ARGV, "{{json .Mounts}}", *ids]
    lines, inspected = _command(inspect, deadline, most)
    whole = 0
    for line in lines:
        try:
            mounts = json.loads(line)
            sources = [mount.get("Source", "") for mount in mounts or []]
        except (ValueError, TypeError, AttributeError):
            continue
        whole += 1
        out.paths.extend(source for source in sources if source.startswith("/"))
    if not inspected or whole != len(ids):
        out.not_read.append(f"{len(ids) - whole} of {len(ids)} containers")
    return out


def _read_regular(path: str | Path) -> bytes:
    """The bytes of a regular file; a link to the null device holds none, and anything else is an OSError.

    The open does not wait, so a pipe with no writer, a socket or a device cannot hold the reader.
    """
    handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(stream.fileno())
        if stat.S_ISCHR(info.st_mode) and info.st_rdev == os.stat(os.devnull).st_rdev:
            return b""
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        return stream.read()


def _read_units(roots: tuple[str, ...], deadline: _Deadline) -> _Reading:
    out = _Reading("units")
    if not roots:
        out.not_read.append("no unit folder is declared")
    seen: set[_Id] = set()
    pending = list(roots)
    while pending:
        if deadline.spent():
            out.not_read.append("time ended")
            break
        folder = pending.pop()
        try:
            info = os.stat(folder)
            if (info.st_dev, info.st_ino) in seen:
                continue
            seen.add((info.st_dev, info.st_ino))
            with os.scandir(folder) as listing:
                entries = list(listing)
        except FileNotFoundError:
            if folder in roots:
                out.not_read.append(f"unit folder {folder} does not exist")
            continue
        except OSError:
            out.not_read.append(f"unit folder {folder}")
            continue
        for entry in entries:
            try:
                if entry.is_dir():
                    pending.append(entry.path)
                    continue
                if not entry.name.endswith(FilesystemUnitFiles.SUFFIXES):
                    continue
                text = os.fsdecode(_read_regular(entry.path))
            except FileNotFoundError:
                continue  # a link to nothing holds no words
            except OSError:
                out.not_read.append(f"unit file {entry.path}")
                continue
            out.texts.append(text)
            if "%h" in text:
                out.not_read.append(f"unit file {entry.path}: home specifier")
    return out


def _lane_of(name: str) -> str | None:
    """The lane a run folder ``rlane-<lane>-<six hex digits>[.ctx]`` belongs to."""
    match = re.fullmatch(r"rlane-(.+)-[0-9a-f]{6}(?:\.ctx)?", name)
    return None if match is None else match[1]


def _listed(
    root: str, out: _Reading, *, declared: bool = False
) -> list[os.DirEntry[str]]:
    """The entries of a folder; a declared one that does not exist was not read, one that vanished since was."""
    try:
        with os.scandir(root) as listing:
            return list(listing)
    except FileNotFoundError:
        if declared:
            out.not_read.append(f"folder {root} does not exist")
        return []
    except OSError:
        out.not_read.append(f"folder {root}")
        return []


def _pid_runs(pid: int) -> bool:
    try:
        os.kill(pid, 0)  # signal 0 asks and sends nothing
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_lanes(row: ModelHostRetention, deadline: _Deadline) -> _Reading:
    out = _Reading("lanes")
    if not row.lane_run_roots and not row.receipt_roots:
        out.not_read.append("no lane or receipt root is declared")
    for root in row.lane_run_roots:
        for entry in _listed(root, out, declared=True):
            lane = _lane_of(entry.name)
            if lane is None:
                continue
            if deadline.spent():
                out.not_read.append("time ended")
                return out
            try:
                pid = int(_read_regular(Path(entry.path) / "run.pid").strip())
            except (FileNotFoundError, NotADirectoryError):
                continue
            except (OSError, ValueError):
                out.not_read.append(f"process id file of {entry.path}")
                continue
            if pid <= 0:
                out.not_read.append(f"process id file of {entry.path}")
            elif _pid_runs(pid):
                out.lanes.add(lane)
    for root in row.receipt_roots:
        for folder in _listed(root, out, declared=True):
            if not folder.is_dir():
                continue
            for entry in _listed(folder.path, out):
                if not entry.name.endswith(".json"):
                    continue
                if deadline.spent():
                    out.not_read.append("time ended")
                    return out
                try:
                    final = json.loads(_read_regular(entry.path)).get("final")
                except (OSError, ValueError, AttributeError):
                    final = None
                if final is False:
                    out.lanes.add(folder.name)
                elif final is not True:
                    out.not_read.append(f"receipt {entry.path}")
    return out


def _read_runners(row: ModelHostRetention) -> _Reading:
    out = _Reading("runners", covers_below=True)
    out.paths = [
        mount.host_root_template.format(id=runner_id)
        for group in row.runner_groups
        for mount in group.mounts
        for runner_id in group.ids
    ]
    return out


def _injected(name: str, found: set[str] | list[str] | None) -> _Reading:
    out = _Reading(name)
    if found is None:
        out.not_read.append(f"{name} unreadable")
    elif name == "lanes":
        out.lanes = set(found)
    elif name == "containers":
        out.paths, out.covers_below = sorted(found), True
    else:
        out.texts = list(found)
    return out


# --- what the sources name ----------------------------------------------------------------------------------------


def _identity(path: str) -> _Id:
    info = os.stat(path)
    return info.st_dev, info.st_ino


@dataclass
class _Uses:
    """Every name a source gave, as text and as the folders it leads to."""

    text: str = ""
    lanes: set[str] = field(default_factory=set)
    # A folder whose identity is here is, or holds, something a source names.
    holding: set[_Id] = field(default_factory=set)
    # A folder under one of these identities is shown by a mount.
    mounted: set[_Id] = field(default_factory=set)
    # What the references themselves are: a folder that holds one of these inodes is in use.
    named: set[_Id] = field(default_factory=set)

    def proven(
        self, path: str, identity: _Id | None, above: list[_Id], inside: set[_Id]
    ) -> bool:
        if any(lane in os.path.basename(path) for lane in self.lanes):
            return True
        if re.search(re.escape(path) + f"(?=\\Z|[/{_DELIMITERS}])", self.text):
            return True
        if identity is None:
            return False
        return (
            identity in self.holding
            or not self.named.isdisjoint(inside)
            or any(one in self.mounted for one in (*above, identity))
        )


def _resolve(readings: list[_Reading], deadline: _Deadline) -> _Uses:
    """Resolve every reference through links; one that cannot be resolved makes its source not complete."""
    uses = _Uses()
    known: dict[str, _Id | None] = {}
    words: list[str] = []
    for reading in readings:
        uses.lanes |= reading.lanes
        words.extend(reading.texts)
        words.extend(reading.paths)
        references = dict.fromkeys(reading.paths)
        for text in reading.texts:
            value = text.partition("=")[2]
            for part in (text, value, *_TOKEN_SPLIT.split(text)):
                references[part] = None
        for reference in references:
            if not reference.startswith("/") or "\0" in reference:
                continue
            if deadline.spent():
                reading.not_read.append("time ended before every reference resolved")
                break
            try:
                real = os.path.realpath(reference)
                identity = _identity(real)
            except OSError as exc:
                if exc.errno not in _ABSENT_ERRNOS:
                    reading.not_read.append(f"reference {reference} did not resolve")
                    continue
                identity = None
            words.append(real)
            if real == "/":
                continue
            if identity is not None:
                uses.named.add(identity)
                if reading.covers_below:
                    uses.mounted.add(identity)
            step = real
            while step != "/":
                if step not in known:
                    try:
                        known[step] = _identity(step)
                    except OSError:
                        known[step] = None
                found = known[step]
                if found is not None:
                    uses.holding.add(found)
                step = os.path.dirname(step)
    uses.text = "\0".join(words)
    return uses


# --- the walk -----------------------------------------------------------------------------------------------------


_O_PATH_NAME = "O_PATH"


def _o_path() -> int:
    """``os.O_PATH``, read at call time because it exists only on Linux.

    These reads open each path component without following a link, which is what
    ``O_PATH`` is for, and host retention runs on the Linux lab hosts. Reading it
    through ``getattr`` stops a type check on a Mac from failing on an attribute
    that platform does not define, and still raises the same ``AttributeError``
    at the same moment a direct ``os.O_PATH`` would. The name is held in
    ``_O_PATH_NAME`` because ruff's B009 rewrites ``getattr`` with a literal
    attribute name straight back to the attribute access this avoids.
    """
    return int(getattr(os, _O_PATH_NAME))


def _kind(mode: int) -> str:
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "directory"
    return "symlink" if stat.S_ISLNK(mode) else "other"


def settle_links(
    links: dict[tuple[int, int], tuple[str, int, int, int, int]],
    sums: dict[str, list[int]],
) -> None:
    """Settle fully-inside links into kind totals."""
    for key, (kind, size, allocated, total, inside) in list(links.items()):
        if inside >= total:
            entry = sums.setdefault(kind, [0, 0])
            entry[0] += size
            entry[1] += allocated
            del links[key]


@dataclass
class _Walk:
    """What one walk of one folder found, kept as running sums so that it does not grow with the files walked.

    Only a file with more than one name has a record of its own: its names are counted against those inside.
    """

    # The inodes a use source names, and which of them this folder holds.
    watched: set[_Id] = field(default_factory=set)
    named_inside: set[_Id] = field(default_factory=set)
    # (kind, size, allocated, names on disk, names found inside)
    links: dict[_Id, tuple[str, int, int, int, int]] = field(default_factory=dict)
    # kind: [size, allocated]
    sums: dict[str, list[int]] = field(default_factory=dict)
    written: hashlib._Hash = field(default_factory=hashlib.sha256)
    protected: bool = False
    nested_git: bool = False
    special: bool = False
    mount_inside: bool = False
    unreadable: bool = False
    cut: bool = False

    @property
    def finished(self) -> bool:
        return not (self.cut or self.unreadable or self.mount_inside)

    def count(self, info: os.stat_result) -> None:
        key = (info.st_dev, info.st_ino)
        if key in self.watched:
            self.named_inside.add(key)
        kind = _kind(info.st_mode)
        allocated = info.st_blocks * 512  # st_blocks counts 512 bytes
        if kind != "directory" and info.st_nlink > 1:
            inside = self.links[key][4] + 1 if key in self.links else 1
            self.links[key] = (kind, info.st_size, allocated, info.st_nlink, inside)
            return
        total = self.sums.setdefault(kind, [0, 0])
        total[0] += info.st_size
        total[1] += allocated

    def record(self, written: tuple[str, int, int, int, int]) -> None:
        """Add one entry to the signature; the walk hands them over in name order."""
        self.written.update(repr(written).encode("utf-8", "surrogateescape"))

    def signature(self) -> str:
        return self.written.hexdigest()


@dataclass(frozen=True)
class _Protection:
    names: frozenset[str]
    file_globs: tuple[str, ...]

    def names_it(self, name: str, is_dir: bool) -> bool:
        if name in self.names:
            return True
        return not is_dir and any(
            fnmatch.fnmatchcase(name, glob) for glob in self.file_globs
        )


def _walk_folder(
    handle: int,
    path: str,
    relative: str,
    walk: _Walk,
    *,
    device: int,
    mount_points: frozenset[str],
    protection: _Protection,
    deadline: _Deadline,
) -> None:
    """Every inode below an open folder; a link is never followed and another mount is never entered."""
    entries: list[os.DirEntry[str]] = []
    try:
        with os.scandir(handle) as listing:
            for entry in listing:
                entries.append(entry)
                if deadline.spent():
                    break
    except OSError:
        walk.unreadable = True
        return
    entries.sort(key=lambda one: one.name)
    for entry in entries:
        if walk.cut or deadline.spent():
            walk.cut = True
            return
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            walk.unreadable = True
            continue
        child = f"{path}/{entry.name}"
        below = f"{relative}/{entry.name}"
        is_dir = stat.S_ISDIR(info.st_mode)
        walk.protected |= protection.names_it(entry.name, is_dir)
        walk.nested_git |= entry.name == ".git"
        walk.special |= not (
            is_dir or stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
        )
        if child in mount_points or info.st_dev != device:
            walk.mount_inside = True
            continue
        walk.count(info)
        walk.record(
            (below, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        )
        if not is_dir:
            continue
        try:
            inner = os.open(entry.name, _OPEN_DIR, dir_fd=handle)
        except OSError:
            walk.unreadable = True
            continue
        try:
            _walk_folder(
                inner,
                child,
                below,
                walk,
                device=device,
                mount_points=mount_points,
                protection=protection,
                deadline=deadline,
            )
        except RecursionError:
            walk.unreadable = True
        finally:
            os.close(inner)
    if deadline.spent():
        walk.cut = True


# --- parents and candidates ---------------------------------------------------------------------------------------


@dataclass
class _Candidate:
    path: str
    name: str
    parent: str
    is_symlink: bool
    info: os.stat_result | None = None
    above: list[_Id] = field(default_factory=list)
    walk: _Walk | None = None


def _open_parent(path: str) -> tuple[int | None, list[_Id], str]:
    """An open handle on the parent, the identities from the root down to it, and why it was not opened.

    Each name is opened from the handle of the folder before it and never through a link, so a name swapped for a link
    after it was looked at is refused by the open itself.
    """
    parts = Path(path).parts[1:]
    above: list[_Id] = []
    handle = os.open("/", _o_path() | os.O_DIRECTORY)
    try:
        for position, name in enumerate(parts):
            flags = _OPEN_DIR if position == len(parts) - 1 else _o_path()
            try:
                info = os.stat(name, dir_fd=handle, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    return None, above, "parent_is_symlink"
                inner = os.open(
                    name, flags | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handle
                )
            except FileNotFoundError:
                return None, above, "not_found"
            except OSError:
                return None, above, "unreadable"
            os.close(handle)
            handle = inner
            info = os.fstat(handle)
            above.append((info.st_dev, info.st_ino))
        opened, handle = handle, -1
        return opened, above, ""
    finally:
        if handle >= 0:
            os.close(handle)


def _list_parent(
    handle: int, parent: str, above: list[_Id], deadline: _Deadline
) -> tuple[list[_Candidate], str]:
    """The immediate folders and links of an open parent, and why the listing stopped."""
    found: list[_Candidate] = []
    reason = ""
    try:
        with os.scandir(handle) as listing:
            for entry in listing:
                is_link = entry.is_symlink()
                if is_link or entry.is_dir(follow_symlinks=False):
                    found.append(
                        _Candidate(
                            path=os.path.join(parent, entry.name),
                            name=entry.name,
                            parent=parent,
                            is_symlink=is_link,
                            above=above,
                        )
                    )
                if deadline.spent():
                    reason = "survey_cut_off"
                    break
    except OSError:
        reason = "unreadable"
    return sorted(found, key=lambda one: one.name), reason


def _blocked_by(facts: ModelHostFolderScopeFacts) -> list[str]:
    """The names of the facts that block a folder, for the count of why."""
    found = [
        name
        for name, value in facts
        if name.startswith(("has_", "holds_", "is_", "overlaps_")) and value
    ]
    if facts.outside_alias in ("proven", "unresolved"):
        found.append(f"outside_alias_{facts.outside_alias}")
    return found


def _overlaps(one: str, other: str) -> bool:
    return one == other or one.startswith(other + "/") or other.startswith(one + "/")


def _outside_alias(path: str, records: list[_MountRecord]) -> OutsideAlias:
    """Whether another mount shows the folder, or a part of it, at a second path."""
    covering: _MountRecord | None = None
    for record in records:
        point = record.mount_point.rstrip("/")
        if (path == record.mount_point or path.startswith(point + "/")) and (
            covering is None or len(record.mount_point) >= len(covering.mount_point)
        ):
            covering = record
    if covering is None or not covering.root.startswith("/"):
        return "unresolved"
    inside = os.path.normpath(
        os.path.join(covering.root, os.path.relpath(path, covering.mount_point))
    )
    for record in records:
        if (
            record.device != covering.device
            or record.mount_point == covering.mount_point
        ):
            continue
        if _overlaps(inside, record.root):
            return "proven"
    return "none"


def _archive_destinations(host: str, row: ModelHostRetention) -> tuple[set[str], bool]:
    """Every folder the row or the archive policy copies into or requires archived, and whether all were read."""
    declared = [age.root for age in row.age_classes if age.archive]
    if row.cold_store is not None and row.cold_store.archive_target is not None:
        declared.append(row.cold_store.archive_target)
    read = True
    try:
        root = RetentionCleanupArchive().root(host)
        if root is not None:
            declared.append(str(root))
    except (OSError, ValueError, StoreSnapshotUnusableError):
        read = False
    found: set[str] = set()
    for path in declared:
        if path:
            found |= {os.path.normpath(path), os.path.realpath(path)}
    return found, read


def _store_links(
    stores: list[str], wanted: set[_Id], deadline: _Deadline
) -> tuple[dict[_Id, list[str]], bool]:
    """The paths under the package stores of each wanted inode, and whether every store was read whole."""
    found: dict[_Id, list[str]] = {}
    whole = True

    def unread(exc: OSError) -> None:
        nonlocal whole
        if not isinstance(exc, FileNotFoundError):
            whole = False

    for store in stores:
        for current, _dirs, files in os.walk(store, onerror=unread):
            if deadline.spent():
                return found, False
            for name in files:
                path = os.path.join(current, name)
                try:
                    info = os.lstat(path)
                except OSError as exc:
                    unread(exc)
                    continue
                key = (info.st_dev, info.st_ino)
                if key in wanted:
                    found.setdefault(key, []).append(path)
    return found, whole


def _inode_facts(
    path: str, walk: _Walk, store: dict[_Id, list[str]], store_read: bool
) -> tuple[ModelHostFolderInodeFact, ...]:
    # The summed entries have every name inside, so they are handed over as one fact for each kind.
    facts = [
        ModelHostFolderInodeFact.model_validate(
            {
                "size": size,
                "allocated_bytes": allocated,
                "kind": kind,
                "links_inside": 1,
                "links_total": 1,
                "links_under_package_store": 0,
            }
        )
        for kind, (size, allocated) in walk.sums.items()
    ]
    for key, (kind, size, allocated, names, inside) in walk.links.items():
        paths = store.get(key, [])
        under = (
            len([one for one in paths if not one.startswith(path + "/")])
            if store_read
            else None
        )
        facts.append(
            ModelHostFolderInodeFact.model_validate(
                {
                    "size": size,
                    "allocated_bytes": allocated,
                    "kind": kind,
                    "links_inside": inside,
                    "links_total": names,
                    "links_under_package_store": under,
                }
            )
        )
    return tuple(facts)


def _expanded(path: str) -> str:
    """The path as listed, or a refusal that names it."""
    text = os.path.expandvars(path)
    if (
        not text.startswith("/")
        or any(mark in text for mark in "${}\0")
        or ".." in text.split("/")
    ):
        raise _RefusedError(f"path {path!r} is not a whole absolute path")
    return os.path.normpath(text)


class HandlerHostFolderRead:
    """``handle(request) -> result``: list, size and judge the folders under the parents; write nothing."""

    def __init__(
        self,
        container: ModelONEXContainer | SimpleNamespace = HOST_RETENTION_SERVICES,
        *,
        references: Callable[[], _ProcessReading | None] | None = None,
        ports: HostRetentionPorts | None = None,
        clock: Callable[[], float] = time.monotonic,
        proc_root: str = "/proc",
    ) -> None:
        self._container = container
        self.references = references
        self.ports = ports
        self.clock = clock
        self.proc_root = proc_root

    @property
    def _settings(self) -> ProtocolHostRetentionSettings:
        settings: ProtocolHostRetentionSettings = self._container.get_service(
            SETTINGS_PROTOCOL
        )
        return settings

    def _declared(self, row: ModelHostRetention) -> tuple[str, ...]:
        """Every declared path as a whole absolute path; a use root that is not one is refused too."""
        for root in (*row.lane_run_roots, *row.receipt_roots, *row.unit_roots):
            _expanded(root)
        request = ModelHostRetentionSettingsRequest(declared_paths_of=row)
        paths = self._settings.handle(request).declared_paths
        return tuple(_expanded(path) for path in paths)

    def handle(self, request: ModelHostFolderReadRequest) -> ModelHostFolderReadResult:
        budget = request.class_budget_seconds
        deadline = _Deadline(self.clock, self.clock() + budget if budget > 0 else None)
        try:
            bounds = ModelRetentionBounds.model_validate(
                node_contract(_NODE)["retention_bounds"]
            )
            row_read = self._settings.handle(
                ModelHostRetentionSettingsRequest(
                    overlay_file=request.overlay_file, written_host=request.host_name
                )
            )
            hosts = cast(ModelHostRetentionOverlay, row_read.overlay).hosts
            if row_read.home_written:
                named = ", ".join(repr(path) for path in row_read.home_written)
                raise _RefusedError(
                    f"declared path {named} is written with '~', which names the home of whoever runs "
                    "the read; declare the whole path"
                )
            if len({one.name for one in hosts}) != len(hosts):
                raise _RefusedError("a host is declared more than once in the overlay")
            row = next((one for one in hosts if one.name == request.host_name), None)
            declared = () if row is None else self._declared(row)
            given = tuple(_expanded(path) for path in request.parents)
        except NodeOverlayNotFoundError as exc:
            return ModelHostFolderReadResult(
                host=request.host_name,
                status="refused",
                refusals=(str(exc), _NO_PARENTS_NOTE),
            )
        except (_RefusedError, RefusalError, ValidationError, NodeOverlayError) as exc:
            return ModelHostFolderReadResult(
                host=request.host_name, status="refused", refusals=(str(exc),)
            )
        parents = () if row is None else choose_parents(given, declared)
        if row is None or not parents:
            return ModelHostFolderReadResult(
                host=request.host_name, status="no_parents_declared"
            )
        return self._read(request.host_name, row, bounds, parents, declared, deadline)

    def _sources(self, row: ModelHostRetention, deadline: _Deadline) -> list[_Reading]:
        """The four sources and the declared runners; each is skipped as not read once the time has ended."""
        ports = self.ports
        proc = Path(self.proc_root)
        references = self.references
        readers: dict[str, Callable[[], _Reading]] = {
            "processes": (lambda: _read_processes(proc, deadline))
            if references is None
            else (lambda: _from_references(references())),
            "containers": (
                lambda: _read_containers(deadline, row.docker_timeout_seconds)
            )
            if ports is None
            else (lambda: _injected("containers", ports.superseded.mount_sources())),
            "units": (lambda: _read_units(row.unit_roots, deadline))
            if ports is None
            else (
                lambda: _injected("units", ports.unit_files.unit_texts(row.unit_roots))
            ),
            "lanes": (lambda: _read_lanes(row, deadline))
            if ports is None
            else (
                lambda: _injected(
                    "lanes",
                    ports.lane_liveness.live_lanes(
                        row.lane_run_roots, row.receipt_roots
                    ),
                )
            ),
        }
        found = [_read_runners(row)]
        for name, reader in readers.items():
            if deadline.spent():
                found.append(_Reading(name, not_read=["time ended"], uncounted=True))
            else:
                found.append(reader())
        return found

    def _read(
        self,
        host: str,
        row: ModelHostRetention,
        bounds: ModelRetentionBounds,
        parents: tuple[str, ...],
        declared: tuple[str, ...],
        deadline: _Deadline,
    ) -> ModelHostFolderReadResult:
        readings = self._sources(row, deadline)
        uses = _resolve(readings, deadline)
        unread = sorted({one.name for one in readings if one.not_read})
        cold = bounds.cold_store
        protection = _Protection(
            frozenset(bounds.protected_leaf_names_always)
            | frozenset(cold.protected_names if cold else ()),
            tuple(cold.protected_file_globs if cold else ()),
        )
        records, table_read = _read_mount_table(Path(self.proc_root))
        points = frozenset(record.mount_point for record in records)
        archives, archives_read = _archive_destinations(host, row)
        every_parent = {*parents, *(os.path.dirname(path) for path in declared)}

        listed: list[ModelHostFolderParent] = []
        candidates: dict[str, _Candidate] = {}
        for parent in parents:
            found, reason = self._list(parent, deadline)
            listed.append(
                ModelHostFolderParent(
                    path=parent,
                    listing="incomplete" if reason else "complete",
                    reason=reason,
                )
            )
            for one in found:
                candidates.setdefault(one.path, one)
        for one in candidates.values():
            if not deadline.spent():
                self._inspect(one, points, protection, deadline, uses.named)

        wanted: set[_Id] = set()
        for one in candidates.values():
            if one.walk is not None and one.walk.finished:
                wanted |= one.walk.links.keys()
        store, store_read = (
            _store_links([cache.path for cache in row.uv_caches], wanted, deadline)
            if wanted
            else ({}, True)
        )

        # Looked at again after the walks: a use found now counts as one, and a source not read now was not read.
        again = self._sources(row, deadline)
        later = _resolve(again, deadline)
        # A second look that only the time limit stopped is the same cut as a walk's.
        second_cut = not unread and any(
            why.startswith("time ended") for one in again for why in one.not_read
        )
        unread = sorted(set(unread) | {one.name for one in again if one.not_read})

        folders = []
        blocked: dict[str, int] = {}
        for one in candidates.values():
            walk = one.walk or _Walk(cut=True)
            finished = one.walk is not None and not one.is_symlink and walk.finished
            sizes = count_sizes(
                _inode_facts(one.path, walk, store, store_read), finished
            )
            identity = None
            if one.info is not None and not one.is_symlink:
                identity = (one.info.st_dev, one.info.st_ino)
            proven = any(
                seen.proven(one.path, identity, one.above, walk.named_inside)
                for seen in (uses, later)
            ) or not later.named.isdisjoint(walk.links)
            alias: OutsideAlias = "none"
            if records:
                alias = _outside_alias(one.path, records)
                if alias == "unresolved" and not table_read:
                    alias = "none"
            facts = ModelHostFolderScopeFacts(
                is_symlink=one.is_symlink,
                holds_another_parent=any(
                    other == one.path or other.startswith(one.path + "/")
                    for other in every_parent
                ),
                has_outside_linked_file=bool(walk.links) if finished else False,
                has_protected_name=walk.protected
                or bool(protection.names & set(Path(one.path).parts)),
                has_nested_git=walk.nested_git,
                has_special_entry=walk.special,
                has_mount_point_inside=walk.mount_inside
                or any(
                    point == one.path or point.startswith(one.path + "/")
                    for point in points
                ),
                overlaps_archive_destination=any(
                    _overlaps(one.path, path) for path in archives
                ),
                outside_alias=alias,
                mount_table_read=table_read,
                archive_destinations_read=archives_read,
                walk_finished=finished,
            )
            scope = decide_scope(facts)
            if scope == "blocked":
                for why in _blocked_by(facts):
                    blocked[why] = blocked.get(why, 0) + 1
            result = decide_result(proven, not unread, finished)
            reason = ""
            if result == "not_seen":
                if one.is_symlink:
                    reason = "symlink"
                elif walk.cut or (second_cut and walk.finished):
                    reason = "survey_cut_off"
                elif not walk.finished:
                    reason = "mount_inside" if walk.mount_inside else "unreadable"
                else:
                    reason = "not_read:" + ",".join(unread)
            if reason == "survey_cut_off":
                finished, sizes = False, count_sizes((), False)
            folders.append(
                ModelHostFolderCandidate(
                    path=one.path,
                    parent=one.parent,
                    result=result,
                    scope=scope,
                    folder_class=_UNKNOWN_CLASS,
                    reason=reason,
                    device=None if one.info is None else one.info.st_dev,
                    inode=None if one.info is None else one.info.st_ino,
                    owner_uid=None if one.info is None else one.info.st_uid,
                    signature=walk.signature() if finished else None,
                    bytes_apparent=sizes.bytes_apparent,
                    bytes_would_come_back=sizes.bytes_would_come_back,
                    outside_linked_files=sizes.outside_linked_files,
                    outside_links_in_package_store=sizes.outside_links_in_package_store,
                )
            )
        looks = [one for one in (*readings, *again) if one.name == "processes"]
        refused: set[int] = set()
        for look in looks:
            refused |= look.pids_not_read
        return ModelHostFolderReadResult(
            host=host,
            status="ok",
            parents=tuple(listed),
            folders=tuple(folders),
            processes_not_read=None
            if any(look.uncounted for look in looks)
            else len(refused),
            blocked_reasons=tuple(sorted(blocked.items())),
        )

    def _list(self, parent: str, deadline: _Deadline) -> tuple[list[_Candidate], str]:
        if deadline.spent():
            return [], "survey_cut_off"
        handle, above, reason = _open_parent(parent)
        if handle is None:
            return [], reason
        try:
            return _list_parent(handle, parent, above, deadline)
        finally:
            os.close(handle)

    def _inspect(
        self,
        one: _Candidate,
        mount_points: frozenset[str],
        protection: _Protection,
        deadline: _Deadline,
        watched: set[_Id],
    ) -> None:
        """Take the entry's own identity and walk it; a link is looked at and never followed."""
        parent, _above, _reason = _open_parent(one.parent)
        if parent is None:
            return
        try:
            one.info = os.stat(one.name, dir_fd=parent, follow_symlinks=False)
            walk = one.walk = _Walk(watched=watched)
            if stat.S_ISLNK(one.info.st_mode):
                one.is_symlink = True
                return
            walk.count(one.info)
            walk.record(("", one.info.st_ino, 0, one.info.st_mtime_ns, 0))
            handle = os.open(one.name, _OPEN_DIR, dir_fd=parent)
            try:
                _walk_folder(
                    handle,
                    one.path,
                    "",
                    walk,
                    device=one.info.st_dev,
                    mount_points=mount_points,
                    protection=protection,
                    deadline=deadline,
                )
            finally:
                os.close(handle)
            settle_links(walk.links, walk.sums)
        except OSError:
            one.walk = one.walk or _Walk()
            one.walk.unreadable = True
        finally:
            os.close(parent)
