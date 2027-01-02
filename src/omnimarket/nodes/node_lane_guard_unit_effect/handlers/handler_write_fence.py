# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The write fence of a lab lane: the kernel refuses a write outside the declared paths (OMN-28167).

``python -m omnimarket.nodes.node_lane_guard_unit_effect.runtime_lane_write_fence -- <command>`` is the word
list a host's lane environment names in ``ONEX_LANE_WRITE_FENCE``; the guard program puts it before the lane's
command. It forks: the child takes a Landlock ruleset (the refusal, inherited by every process it starts and never
widened again) and then runs the command; the parent stays outside and only names what was refused. A Landlock
refusal is a bare "Permission denied" to the program that meets it, so the child also installs a seccomp filter that
shows the parent each call that would write, before the kernel judges it. The parent always lets the call continue:
it decides nothing. A socket file's bind and a write made through io_uring are refused but not named.

Where the lane may write: its own folders (the contract's ``own_paths``), the device files of ``device_paths``, the
host's row of the settings record ``lane_write_fence``, and a temp folder of its own made under that row's
``temp_root`` and removed at the end. None of these may lie on the system drive the row names: a path there is named
and the command is not started.

The row also names local service sockets the command must not reach, since a service behind one writes with its own
rights and not the lane's. The child moves into the row's AppArmor profile, then tries each; while one is not refused,
the command is not started.
"""

from __future__ import annotations

import contextlib
import ctypes
import fcntl
import json
import os
import platform
import re
import select
import shutil
import signal
import socket
import stat
import struct
import sys
import tempfile
from argparse import ArgumentParser
from collections import deque
from collections.abc import Mapping, Sequence
from importlib.resources import files
from typing import Any

import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_snapshot_overlay,
)
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.overlay_documents.model_lane_write_fence_overlay import (
    ModelLaneWriteFenceHost,
    ModelLaneWriteFenceOverlay,
)
from omnimarket.nodes.node_lane_guard_unit_effect.models.model_write_fence import (
    ModelWriteFenceDeclaration,
    ModelWriteFenceRequest,
    ModelWriteFenceResult,
)

CONTRACT = files("omnimarket.nodes.node_lane_guard_unit_effect") / "contract.yaml"
EXIT_REFUSED = os.EX_CONFIG

# The kernel's interface (linux/landlock.h, linux/seccomp.h, linux/filter.h), x86_64. None of these is a setting.
_SYS_SECCOMP, _SYS_CREATE_RULESET, _SYS_ADD_RULE, _SYS_RESTRICT = 317, 444, 445, 446
_PR_SET_NO_NEW_PRIVS, _PR_SET_CHILD_SUBREAPER = 38, 36
_WRITE_FILE, _TRUNCATE = 1 << 1, 1 << 14
_FILE_RIGHTS = _WRITE_FILE | _TRUNCATE
# write, remove dir and file, make char, dir, reg, sock, fifo, block and sym, refer, truncate
_DIR_RIGHTS = _FILE_RIGHTS | sum(1 << bit for bit in range(4, 14))
_SET_MODE_FILTER, _NEW_LISTENER, _WAIT_KILLABLE_RECV = 1, 1 << 3, 1 << 5
_RET_ALLOW, _RET_USER_NOTIF, _ARCH_X86_64 = 0x7FFF0000, 0x7FC00000, 0xC000003E
_BPF_LOAD, _BPF_JEQ, _BPF_JSET, _BPF_RET = 0x20, 0x15, 0x45, 0x06
_NOTIF_RECV, _NOTIF_SEND, _CONTINUE = 0xC0502100, 0xC0182101, 1
_NOTIF_FORMAT, _RESPONSE_FORMAT = "<QIIiIQ6Q", "<QqiI"
_NOTIF_BYTES = struct.calcsize(_NOTIF_FORMAT)
_AT_FDCWD = -100
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC
_DESCRIPTOR = re.compile(r"/proc/\d+(/task/\d+)?/fd/-?\d+")

# syscall number -> (the argument that holds open flags, ((dirfd argument, path argument, what it does), ...))
_Target = tuple[int | None, int, str]
_WATCHED: dict[int, tuple[int | None, tuple[_Target, ...]]] = {
    2: (1, ((None, 0, "open"),)),  # open
    257: (2, ((0, 1, "open"),)),  # openat
    437: (None, ((0, 1, "open2"),)),  # openat2
    85: (None, ((None, 0, "change"),)),  # creat
    76: (None, ((None, 0, "change"),)),  # truncate
    83: (None, ((None, 0, "make"),)),  # mkdir
    258: (None, ((0, 1, "make"),)),  # mkdirat
    133: (None, ((None, 0, "make"),)),  # mknod
    259: (None, ((0, 1, "make"),)),  # mknodat
    88: (None, ((None, 1, "make"),)),  # symlink
    266: (None, ((1, 2, "make"),)),  # symlinkat
    84: (None, ((None, 0, "remove"),)),  # rmdir
    87: (None, ((None, 0, "remove"),)),  # unlink
    263: (None, ((0, 1, "remove"),)),  # unlinkat
    82: (None, ((None, 0, "remove"), (None, 1, "replace"))),  # rename
    264: (None, ((0, 1, "remove"), (2, 3, "replace"))),  # renameat
    316: (None, ((0, 1, "remove"), (2, 3, "replace"))),  # renameat2
    86: (None, ((None, 0, "remove"), (None, 1, "make"))),  # link
    265: (None, ((0, 1, "remove"), (2, 3, "make"))),  # linkat
}


class _PathBeneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


class _FilterProgram(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def _libc() -> Any:
    return ctypes.CDLL(None, use_errno=True)


def _syscall(number: int, *args: object) -> int:
    result = int(_libc().syscall(ctypes.c_long(number), *args))
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, f"system call {number}: {os.strerror(code)}")
    return result


def _restrict(writable: Sequence[str], min_abi: int) -> None:
    """Take the ruleset on this process: writes under ``writable`` only. A path that does not exist grants nothing."""
    abi = _syscall(_SYS_CREATE_RULESET, None, ctypes.c_size_t(0), ctypes.c_uint(1))
    if abi < min_abi:
        raise OSError(f"Landlock ABI {abi}, the fence needs {min_abi}")
    handled = ctypes.c_uint64(_DIR_RIGHTS)
    ruleset = _syscall(
        _SYS_CREATE_RULESET,
        ctypes.byref(handled),
        ctypes.c_size_t(ctypes.sizeof(handled)),
        ctypes.c_uint(0),
    )
    for path in writable:
        try:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except FileNotFoundError:
            continue
        is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        rule = _PathBeneath(_DIR_RIGHTS if is_dir else _FILE_RIGHTS, fd)
        _syscall(_SYS_ADD_RULE, ruleset, 1, ctypes.byref(rule), ctypes.c_uint(0))
        os.close(fd)
    if _libc().prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "no_new_privs was refused")
    _syscall(_SYS_RESTRICT, ruleset, ctypes.c_uint(0))
    os.close(ruleset)


def _close_sockets(profile: str | None, sockets: Sequence[str]) -> None:
    """Move this process into ``profile``, then try each socket. Only the kernel's own "permission denied", or
    nothing at that path, counts as closed; the profile's word is not taken."""
    if profile:
        try:
            with open(
                "/proc/self/attr/apparmor/current", "w", encoding="ascii"
            ) as attribute:
                attribute.write(f"changeprofile {profile}")
        except OSError as exc:
            raise OSError(f"the profile {profile} was not taken: {exc}") from exc
    for path in sockets:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as attempt:
            try:
                attempt.connect(path)
            except (PermissionError, FileNotFoundError):
                continue
            except OSError:
                pass  # the path let the attempt through, whatever answered
        raise PermissionError(f"the socket {path} is not closed to the command")


def _word(code: int, value: int, jump_true: int = 0, jump_false: int = 0) -> bytes:
    return struct.pack("<HBBI", code, jump_true, jump_false, value)


def _filter_words() -> bytes:
    """The filter: each watched call asks the listener; an open only when its flags would write."""
    notify, allow = _word(_BPF_RET, _RET_USER_NOTIF), _word(_BPF_RET, _RET_ALLOW)
    words = [
        _word(_BPF_LOAD, 4),
        _word(_BPF_JEQ, _ARCH_X86_64, 1, 0),
        allow,
        _word(_BPF_LOAD, 0),
    ]
    for number, (flags_at, _targets) in _WATCHED.items():
        if flags_at is None:
            words += [_word(_BPF_JEQ, number, 0, 1), notify]
        else:
            words += [
                _word(_BPF_JEQ, number, 0, 4),
                _word(_BPF_LOAD, 16 + 8 * flags_at),
                _word(_BPF_JSET, _WRITE_FLAGS, 0, 1),
                notify,
                allow,
            ]
    return b"".join([*words, allow])


def _listen() -> int:
    """Install the filter and return its listener's file descriptor."""
    words = _filter_words()
    held = ctypes.create_string_buffer(words, len(words))
    program = _FilterProgram(len(words) // 8, ctypes.cast(held, ctypes.c_void_p))
    try:
        return _syscall(
            _SYS_SECCOMP,
            _SET_MODE_FILTER,
            _NEW_LISTENER | _WAIT_KILLABLE_RECV,
            ctypes.byref(program),
        )
    except OSError:  # a kernel without the killable wait
        return _syscall(
            _SYS_SECCOMP, _SET_MODE_FILTER, _NEW_LISTENER, ctypes.byref(program)
        )


def _memory(pid: int, address: int, size: int) -> bytes:
    fd = os.open(f"/proc/{pid}/mem", os.O_RDONLY)
    try:
        return os.pread(fd, size, address)
    finally:
        os.close(fd)


def _resolved(pid: int, dirfd: int, path: str, *, follow: bool, max_links: int) -> str:
    """The file the kernel would judge for this caller, or "" when there is none: a call that fails by itself, or a
    descriptor that holds no file of the file system (a pipe, a socket, an unnamed memory file).

    The one place a name is resolved. It goes one name at a time, as the kernel does, so "self" and every descriptor
    are the caller's wherever they stand: written out, behind a link, or in the middle of the path."""
    if not path.startswith("/"):
        at = ctypes.c_int(dirfd & 0xFFFFFFFF).value
        base = "cwd" if at == _AT_FDCWD else f"fd/{at}"
        path = f"/proc/{pid}/{base}/{path}"
    names = deque(path.split("/"))
    done, links = "/", 0
    while names:
        name = names.popleft()
        if name in ("", "."):
            continue
        if name == "..":  # of where the walk has got to, not of the text before it
            done = os.path.dirname(done)
            continue
        step = os.path.join(done, name)
        if step in ("/proc/self", "/proc/thread-self"):  # here they would mean us
            done = f"/proc/{pid}"
            continue
        if not names and not follow:
            return step
        try:
            target = os.readlink(step)
        except OSError:  # not a link, or nothing there yet
            if _DESCRIPTOR.fullmatch(step):  # a descriptor that is not open
                return ""
            done = step
            continue
        if _DESCRIPTOR.fullmatch(step):  # the kernel's own link: it names what is held
            if not target.startswith("/") or target.startswith("/memfd:"):
                return ""
            done = target
            continue
        links += 1
        if links > max_links:
            return ""
        if target.startswith("/"):
            done = "/"
        names.extendleft(reversed(target.split("/")))
    return done


def _under(path: str, roots: Sequence[str]) -> bool:
    return any(path == root or path.startswith(root + os.sep) for root in roots)


def _would_refuse(action: str, flags: int, path: str) -> bool:
    """Whether a call on a path outside the fence is one the kernel turns down for the fence: a call that would
    fail anyway (the name already exists, or does not) is not a refused write."""
    exists = os.path.lexists(path)
    if action == "make":
        return not exists
    if action == "remove":
        return exists
    if action in ("change", "replace"):
        return True
    if flags & os.O_CREAT:
        if not exists:
            return True
        if flags & os.O_EXCL:
            return False
    return exists and bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_TRUNC))


def _judge(
    pid: int, number: int, args: Sequence[int], roots: Sequence[str], max_links: int
) -> list[str]:
    """The paths of one watched call that lie outside ``roots`` and would be refused."""
    flags_at, targets = _WATCHED[number]
    refused: list[str] = []
    for dirfd_at, path_at, action in targets:
        raw = _memory(pid, args[path_at], 4096).split(b"\0", 1)[0]
        if not raw:
            continue
        dirfd = _AT_FDCWD if dirfd_at is None else args[dirfd_at]
        follow = action in ("open", "open2", "change")
        path = _resolved(
            pid, dirfd, os.fsdecode(raw), follow=follow, max_links=max_links
        )
        if not path or _under(path, roots):
            continue
        flags = 0
        if action == "open2":
            flags = struct.unpack("<Q", _memory(pid, args[2], 8))[0]
        elif flags_at is not None:
            flags = args[flags_at]
        if _would_refuse(action, flags, path):
            refused.append(path)
    return refused


def _write_report(report_path: str, refused: Sequence[str]) -> None:
    """The names so far, replaced atomically, so a lane killed a moment later still has them."""
    held = f"{report_path}.tmp"
    os.makedirs(os.path.dirname(report_path), exist_ok=True)
    with open(held, "w", encoding="utf-8") as handle:
        json.dump(list(refused), handle)
    os.replace(held, report_path)


def _answer_one(
    listener: int,
    roots: Sequence[str],
    refused: dict[str, None],
    report_path: str | None,
    max_named: int,
    max_links: int,
) -> None:
    """Take one waiting call, name it when the fence will refuse it, and let it continue."""
    notice = bytearray(_NOTIF_BYTES)
    try:
        fcntl.ioctl(listener, _NOTIF_RECV, notice, True)
    except OSError:  # the caller is gone
        return
    ident, pid, _flags, number, _arch, _ip, *args = struct.unpack(_NOTIF_FORMAT, notice)
    try:
        new = [
            p for p in _judge(pid, number, args, roots, max_links) if p not in refused
        ]
        if new and len(refused) < max_named:
            refused.update(dict.fromkeys(new))
            if report_path:
                _write_report(report_path, list(refused))
    except Exception as exc:
        # The name is lost, the refusal is not: the kernel judges the call whatever is said here. Nothing may end
        # this loop, because a closed listener fails every later write of the lane.
        sys.stderr.write(
            f"lane write fence: a call was not named: {type(exc).__name__}\n"
        )
    finally:
        answer = struct.pack(_RESPONSE_FORMAT, ident, 0, 0, _CONTINUE)
        with contextlib.suppress(OSError):
            fcntl.ioctl(listener, _NOTIF_SEND, answer)


class HandlerWriteFence:
    """Run one command inside the fence and name what the fence refused it."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._declared = container.get_service(ModelWriteFenceDeclaration)

    def handle(self, request: ModelWriteFenceRequest) -> ModelWriteFenceResult:
        if not sys.platform.startswith("linux") or platform.machine() != "x86_64":
            return ModelWriteFenceResult(
                exit_code=EXIT_REFUSED,
                refusal="the write fence needs Linux on x86_64",
            )
        roots = tuple(os.path.realpath(p) for p in request.writable)
        ours, theirs = socket.socketpair()
        # a process a lane leaves behind stays our descendant, so its memory can still be read for the name
        _libc().prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
        sys.stdout.flush()
        sys.stderr.flush()
        child = os.fork()
        if child == 0:
            ours.close()
            self._run_fenced(request, roots, theirs)
        theirs.close()
        # the guard signals the whole group: the command answers it, and this process stays to the end
        previous = {
            sig: signal.signal(sig, signal.SIG_IGN)
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        }
        try:
            message, listeners, _flags, _address = socket.recv_fds(ours, 4096, 1)
            if not listeners:
                os.waitpid(child, 0)
                why = message.decode("utf-8", "replace") or "the child ended"
                return ModelWriteFenceResult(exit_code=EXIT_REFUSED, refusal=why)
            refused: dict[str, None] = {}
            status = self._serve(
                listeners[0], child, roots, refused, request.report_path
            )
            os.close(listeners[0])
            return ModelWriteFenceResult(
                exit_code=os.waitstatus_to_exitcode(status),
                refused_writes=tuple(refused),
            )
        finally:
            ours.close()
            for sig, old in previous.items():
                signal.signal(sig, old)

    def _run_fenced(
        self,
        request: ModelWriteFenceRequest,
        roots: Sequence[str],
        channel: socket.socket,
    ) -> None:
        """The child: fence, hand the listener to the parent, become the command. It never returns."""
        code = EXIT_REFUSED
        try:
            for sig in (signal.SIGINT, signal.SIGPIPE, signal.SIGXFSZ):
                signal.signal(sig, signal.SIG_DFL)
            env = dict(process_environment())
            env[self._declared.fenced_env] = "1"
            if request.temp_dir:
                env.update(
                    dict.fromkeys(self._declared.temp_env_names, request.temp_dir)
                )
            _close_sockets(request.socket_profile, request.closed_sockets)
            _restrict(roots, self._declared.min_landlock_abi)
            listener = _listen()
            socket.send_fds(channel, [b"fenced"], [listener])
            os.close(listener)
            channel.close()
            code = 127
            os.execvpe(request.command[0], list(request.command), env)
        except BaseException as exc:
            why = f"{type(exc).__name__}: {exc}"
            with contextlib.suppress(OSError):
                channel.send(why.encode())
            sys.stderr.write(f"lane write fence: {why}\n")
            sys.stderr.flush()
        finally:
            os._exit(code)

    def _serve(
        self,
        listener: int,
        child: int,
        roots: Sequence[str],
        refused: dict[str, None],
        report_path: str | None,
    ) -> int:
        """Answer the listener until the command ends; return its wait status."""
        poller = select.poll()
        poller.register(listener, select.POLLIN)
        status: int | None = None
        limit = self._declared.max_named
        while status is None:
            for _fd, events in poller.poll(self._declared.poll_ms):
                if events & select.POLLIN:
                    _answer_one(
                        listener,
                        roots,
                        refused,
                        report_path,
                        limit,
                        self._declared.max_links,
                    )
                else:
                    poller.unregister(listener)
            with contextlib.suppress(ChildProcessError):
                while True:
                    pid, ended = os.waitpid(-1, os.WNOHANG)
                    if pid == 0:
                        break
                    if pid == child:
                        status = ended
        return status


def load_declaration() -> ModelWriteFenceDeclaration:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return ModelWriteFenceDeclaration(**document["write_fence"])


def _expanded(path: str, lane: str, cwd: str) -> str:
    return os.path.expandvars(path.replace("{cwd}", cwd).replace("{lane}", lane))


def _drive_of(path: str) -> int:
    """The device a path lies on, or will lie on once it is made."""
    real = os.path.realpath(path)
    while not os.path.exists(real):
        real = os.path.dirname(real)
    return os.stat(real).st_dev


def refuse_system_drive(paths: Sequence[str], system_drive: str) -> None:
    """Refuse the start when a path lies on the system drive. A folder bound there from a data drive does not."""
    drive = os.stat(system_drive).st_dev
    held = [path for path in paths if _drive_of(path) == drive]
    if held:
        raise ValueError(f"on the system drive: {', '.join(held)}")


def fenced_paths(
    declared: ModelWriteFenceDeclaration,
    row: ModelLaneWriteFenceHost,
    lane: str,
    cwd: str,
) -> tuple[str, ...]:
    """Everything one lane may write besides its temp folder. Its own folders are made first: a folder that does
    not exist cannot be granted, and its parent is not the lane's to write. The home folder, and any folder that
    holds it (the whole disk among them), is refused as a grant."""
    named = (*declared.own_paths, *(declared.lane_paths if lane else ()))
    own = [
        path
        for path in (_expanded(p, lane, cwd) for p in named)
        if os.path.isabs(path) and "$" not in path
    ]
    listed = [_expanded(p, lane, cwd) for p in row.writable]
    paths = [*own, *declared.device_paths, *listed]
    home = os.path.realpath(os.path.expandvars("$HOME")) + os.sep
    for path in paths:
        if home.startswith(os.path.realpath(path).rstrip(os.sep) + os.sep):
            raise ValueError(f"{path} is too wide to grant")
    refuse_system_drive([*own, *listed], row.system_drive)
    for path in own:
        os.makedirs(path, exist_ok=True)
    return tuple(paths)


def lane_of(unit: str) -> str:
    """The lane of a guard unit ``onexlane-<lane>-<id>``, or "" for a command no guard started."""
    return unit.removeprefix("onexlane-").rsplit("-", 1)[0]


def build_container(
    declared: ModelWriteFenceDeclaration, handler_class: type[HandlerWriteFence]
) -> ModelONEXContainer:
    """The container one fenced run is made from: the declaration and the handler."""
    container = ModelONEXContainer()
    registry = container.service_registry
    run_coro_sync(
        registry.register_instance(
            interface=ModelWriteFenceDeclaration, instance=declared
        )
    )
    run_coro_sync(
        registry.register_instance(
            interface=handler_class, instance=handler_class(container)
        )
    )
    return container


def _end_as(code: int) -> int:
    """End as the command did: a signal of its own is raised again, so the guard reads the same cause."""
    if code < 0:
        with contextlib.suppress(OSError, ValueError):
            signal.signal(-code, signal.SIG_DFL)
        os.kill(os.getpid(), -code)
        return 128 - code
    return code


def run(
    argv: Sequence[str],
    environ: Mapping[str, str],
    handler_class: type[HandlerWriteFence],
) -> int:
    """The call the guard program makes before a lane's command: ``[options] -- <command>``. The options are what a
    unit runner knows of its host, for a command whose own environment may say otherwise."""
    words = list(argv)
    at = words.index("--") if "--" in words else 0
    command = words[at + 1 :] if "--" in words else words
    parser = ArgumentParser(allow_abbrev=False)
    for option in ("--host", "--store-root", "--temp-dir"):
        parser.add_argument(option, default="")
    given = parser.parse_args(words[:at])
    if not command:
        sys.stderr.write("usage: -- <command>\n")
        return os.EX_USAGE
    declared = load_declaration()
    # already inside a fence, which holds; a unit's word for it is not taken
    if environ.get(declared.fenced_env) and not given.host:
        os.execvp(command[0], command)
    host = (
        given.host
        or environ.get(declared.host_name_env)
        or os.uname().nodename.split(".")[0]
    )
    said: dict[str, object] = {"host": host, "fenced": False}
    temp_dir = ""
    try:
        record = read_snapshot_overlay(
            declared.settings_overlay_id,
            ModelLaneWriteFenceOverlay,
            given.store_root or os.path.expandvars(declared.store_snapshot_root),
        )
        row = record.hosts.get(host) if record else None
        if row is None:
            sys.stderr.write(f"LANE-GUARD-FENCE {json.dumps(said, sort_keys=True)}\n")
            sys.stderr.flush()
            os.execvp(command[0], command)
        lane = lane_of(environ.get(declared.unit_env, ""))
        cwd = os.getcwd()
        writable = fenced_paths(declared, row, lane, cwd)
        temp_root = given.temp_dir or _expanded(row.temp_root, lane, cwd)
        refuse_system_drive([temp_root], row.system_drive)
        os.makedirs(temp_root, exist_ok=True)
        temp_dir = given.temp_dir or tempfile.mkdtemp(prefix="lane-", dir=temp_root)
    except (StoreSnapshotUnusableError, OSError, ValueError) as exc:
        sys.stderr.write(
            f"LANE-GUARD-FENCE-REFUSED {type(exc).__name__}: {exc}; the command was not started\n"
        )
        return EXIT_REFUSED
    said.update(
        fenced=True,
        writable=[*writable, temp_dir],
        closed_sockets=row.closed_sockets,
    )
    sys.stderr.write(f"LANE-GUARD-FENCE {json.dumps(said, sort_keys=True)}\n")
    handler = build_container(declared, handler_class).get_service(handler_class)
    try:
        result = handler.handle(
            ModelWriteFenceRequest(
                command=tuple(command),
                writable=(*writable, temp_dir),
                temp_dir=temp_dir,
                closed_sockets=tuple(row.closed_sockets),
                socket_profile=row.socket_profile,
                report_path=environ.get(declared.report_env) or None,
            )
        )
    finally:
        if not given.temp_dir:  # its runner removes the one it gave
            shutil.rmtree(temp_dir, ignore_errors=True)
    if result.refusal:
        sys.stderr.write(f"LANE-GUARD-FENCE-REFUSED {result.refusal}\n")
        return EXIT_REFUSED
    for path in result.refused_writes:
        sys.stderr.write(
            f"lane write fence: refused a write outside the lane's paths: {path}\n"
        )
    return _end_as(result.exit_code)
