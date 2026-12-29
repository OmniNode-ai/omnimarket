# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28167: a lane's unit has its own /tmp on the host's declared data disk, and it goes when the unit ends.

On 2026-12-26 lanes that wrote the literal ``/tmp`` filled the system disks of three lab hosts although their text named
``$TMPDIR``. The live tests run the guard program on a Linux host with a user manager and a passwordless ``sudo`` (every lab host;
a hosted CI runner skips them) and each carries its planted fault: the same run with one line of the program taken out must fail
the property. The tests above them hold the rules that need no mount, on any host.
"""

from __future__ import annotations

import builtins
import errno
import fcntl
import hashlib
import io
import json
import os
import pwd
import resource
import shutil
import signal
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_lane_guard_unit_effect import (
    runtime_lane_guard_host as gh,
)

SOURCE = Path(gh.__file__).read_text(encoding="utf-8")
UNIT = "onexlane-fixture-1"


def _ok(*_args: object, **_kwargs: object) -> SimpleNamespace:
    return SimpleNamespace(returncode=0, stdout="", stderr="")


def _refuse(*_args: object, **_kwargs: object) -> SimpleNamespace:
    return SimpleNamespace(
        returncode=1, stdout="", stderr="sudo: a password is required"
    )


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A declared root; the test's own folder may lie under /tmp, so the system folders are renamed for the pure tests."""
    monkeypatch.setattr(
        gh, "SYSTEM_TMP", (str(tmp_path / "host"), str(tmp_path / "hostvar"))
    )
    for name in ("host", "hostvar", "data"):
        (tmp_path / name).mkdir()
    return tmp_path / "data"


def _declare(home: Path, value: str) -> Path:
    path = home / gh.DECLARED_ENV_FILE
    path.parent.mkdir(parents=True)
    path.write_text(f"LAB_WORK_ROOT=/x\nTMPDIR={value}\n", encoding="utf-8")
    return home


def test_the_host_row_is_the_one_declaration_and_wins_over_the_callers_tmpdir(
    root: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    home = _declare(tmp_path / "home", str(root))
    assert gh.tmp_root({"TMPDIR": str(other), "HOME": str(home)}) == str(root.resolve())
    assert gh.tmp_root({"TMPDIR": str(other), "HOME": str(tmp_path / "nohome")}) == str(
        other.resolve()
    )


@pytest.mark.parametrize(
    "value", ["", "relative", "/does/not/exist", "SYSTEM", "SYSTEM/sub"]
)
def test_a_root_that_is_absent_or_on_the_system_folder_is_no_declaration(
    root: Path, tmp_path: Path, value: str
) -> None:
    system = tmp_path / "host"
    (system / "sub").mkdir()
    value = value.replace("SYSTEM", str(system))
    assert gh.tmp_root({"TMPDIR": value, "HOME": str(tmp_path / "nohome")}) == ""


def test_a_unit_started_inside_a_unit_gets_a_folder_beside_it(
    root: Path, tmp_path: Path
) -> None:
    outer = root / "u-0123456789ab"
    outer.mkdir()
    assert gh.tmp_root({"TMPDIR": str(outer), "HOME": str(tmp_path / "nohome")}) == str(
        root.resolve()
    )


def test_a_host_that_cannot_mount_runs_the_command_as_before_and_says_why(
    root: Path, tmp_path: Path
) -> None:
    env = {"TMPDIR": str(root)}
    got = gh.give_unit_tmp(
        UNIT,
        ["true"],
        env,
        gh.MODE_SCOPE,
        run=_refuse,
    )
    assert got == (
        None,
        {"private": False, "why": "sudo: a password is required"},
        ["true"],
    )
    assert env == {"TMPDIR": str(root)}
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("cause", ["file_in_the_way", "full_disk"])
def test_a_folder_that_cannot_be_made_runs_the_command_as_before_and_says_why(
    root: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    folder = root / f"u-{hashlib.sha256(UNIT.encode()).hexdigest()[:12]}"
    if cause == "file_in_the_way":
        folder.write_text("not a folder", encoding="utf-8")
        expected = "FileExistsError"
    else:
        real_mkdir = Path.mkdir

        def mkdir(path: Path, *args: Any, **kwargs: Any) -> None:
            if path == folder:
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            real_mkdir(path, *args, **kwargs)

        monkeypatch.setattr(Path, "mkdir", mkdir)
        expected = "OSError"
    mounts: list[object] = []
    env = {"TMPDIR": str(root)}
    got = gh.give_unit_tmp(
        UNIT, ["true"], env, gh.MODE_SCOPE, run=lambda *a, **_: mounts.append(a)
    )
    why = f"cannot make a folder under {root.resolve()}: {expected}"
    assert got == (None, {"private": False, "why": why}, ["true"])
    assert env == {"TMPDIR": str(root)}
    assert mounts == []


def test_no_declared_root_and_no_linux_leave_the_command_alone(
    root: Path, tmp_path: Path
) -> None:
    for mode, tmpdir in ((gh.MODE_SCOPE, ""), (gh.MODE_WATCHDOG, str(root))):
        unit_tmp, info, command = gh.give_unit_tmp(
            UNIT,
            ["true"],
            {"TMPDIR": tmpdir},
            mode,
            run=_ok,
        )
        assert (unit_tmp, info["private"], command) == (None, False, ["true"])


def test_the_command_and_the_settings_reach_no_command_line(
    root: Path, tmp_path: Path
) -> None:
    env = {"TMPDIR": str(root)}
    unit_tmp, info, argv = gh.give_unit_tmp(
        UNIT,
        ["bash", "-c", "a private prompt"],
        env,
        gh.MODE_SCOPE,
        run=_ok,
    )
    assert unit_tmp is not None
    assert info["private"] is True
    assert not any("a private prompt" in word for word in argv)
    assert json.loads(env[gh.ENTER_ENV])["argv"] == ["bash", "-c", "a private prompt"]
    assert env["TMPDIR"] == str(unit_tmp.folder)
    assert (
        len(str(unit_tmp.folder.name)) == 14
    )  # a socket path under it stays below 108 characters
    assert gh.end_unit_tmp(unit_tmp) is True
    assert list(root.iterdir()) == []


def test_shared_names_point_at_the_host_and_a_new_project_lock_is_handed_back(
    root: Path, tmp_path: Path
) -> None:
    host = tmp_path / "host"
    (host / "uv-aa.lock").touch()
    (host / "private.txt").touch()
    script = host / "staged" / "run.sh"
    script.parent.mkdir()
    script.touch()
    unit_tmp = gh.prepare_unit_tmp(
        UNIT, str(root), ["bash", str(script)], "", str(host)
    )
    view = gh.TMP_VIEW + gh.SYSTEM_TMP[0]
    assert os.readlink(unit_tmp.folder / "uv-aa.lock") == f"{view}/uv-aa.lock"
    assert (
        os.readlink(unit_tmp.folder / "omninode-heavy-suite.lock")
        == f"{view}/omninode-heavy-suite.lock"
    )
    assert os.readlink(unit_tmp.folder / "staged") == f"{view}/staged"
    assert not (unit_tmp.folder / "private.txt").is_symlink()
    (unit_tmp.folder / "uv-bb.lock").touch()
    assert gh.remove_unit_tmp(unit_tmp.folder, _ok, str(host)) is True
    assert (host / "uv-bb.lock").is_file()
    assert script.is_file()


def test_a_lock_handed_back_to_the_host_is_for_its_owner_alone(
    root: Path, tmp_path: Path
) -> None:
    host = tmp_path / "host"
    unit_tmp = gh.prepare_unit_tmp(UNIT, str(root), [], "", str(host))
    (unit_tmp.folder / "uv-bb.lock").touch()
    before = os.umask(0)  # so the mode read is the mode the program asks for
    try:
        assert gh.remove_unit_tmp(unit_tmp.folder, _ok, str(host)) is True
    finally:
        os.umask(before)
    assert stat.S_IMODE((host / "uv-bb.lock").stat().st_mode) == 0o600


def test_only_a_folder_the_program_named_is_ever_removed(root: Path) -> None:
    keep = root / "keep"
    keep.mkdir()
    linked = root / "u-0123456789ab"
    linked.symlink_to(keep)
    assert gh.remove_unit_tmp(keep) is False
    assert gh.remove_unit_tmp(linked) is False
    assert keep.is_dir()


def test_the_sweep_takes_a_dead_guards_folder_and_never_a_live_one(
    root: Path, tmp_path: Path
) -> None:
    host = str(tmp_path / "host")
    dead, live_guard, live_process = (
        gh.prepare_unit_tmp(f"onexlane-{n}", str(root), [], "", host)
        for n in ("dead", "guard", "process")
    )
    dead.lock.close()
    live_process.lock.close()
    table = [gh.Proc(1, 0, 1.0, 1, "x", tag="onexlane-process")]
    later = time.time() + gh.GRACE_S + 5
    assert (
        gh.sweep_unit_tmp(str(root), lambda: table) == []
    )  # a folder being made right now is left alone
    assert gh.sweep_unit_tmp(str(root), lambda: table, now=later) == ["onexlane-dead"]
    assert not dead.folder.exists()
    assert live_guard.folder.is_dir()
    assert live_process.folder.is_dir()


@pytest.mark.parametrize(
    "name",
    [
        "omninode-heavy-suite.lock",
        "omninode-worktree-classifier.lock",
        "omninode-data-scan.lock",
        "deploy-agent.lock",
        "rebase-wave.lock",
        "cron-quick-merge.lock",
        ".omniclaude-auto-pull.lock",
        "onex-hook-preflight-slots-{uid}",
        "omniclaude-delegation.sock",
        "omniclaude-delegation.pid",
        ".X11-unix",
    ],
)
def test_every_shared_name_points_at_the_host_before_its_first_holder(
    root: Path, tmp_path: Path, name: str
) -> None:
    host = tmp_path / "host"
    name = name.format(uid=os.getuid())
    unit_tmp = gh.prepare_unit_tmp(UNIT, str(root), [], "", str(host))
    assert (
        os.readlink(unit_tmp.folder / name) == f"{gh.TMP_VIEW}{gh.SYSTEM_TMP[0]}/{name}"
    )
    if name.startswith("onex-"):
        assert (host / name).is_dir()


def test_a_nested_units_staged_script_is_the_one_in_the_outer_units_folder(
    root: Path, tmp_path: Path
) -> None:
    host = tmp_path / "host"
    script = host / "staged" / "run.sh"
    script.parent.mkdir()
    script.touch()
    outer = str(root / "u-0123456789ab")
    unit_tmp = gh.prepare_unit_tmp(
        UNIT, str(root), ["bash", str(script)], outer, str(host)
    )
    assert os.readlink(unit_tmp.folder / "staged") == f"{outer}/staged"


def test_a_unit_started_inside_a_unit_is_given_the_outer_folders_staged_script(
    root: Path, tmp_path: Path
) -> None:
    outer = root / "u-0123456789ab"
    outer.mkdir()
    script = tmp_path / "hostvar" / "staged" / "run.sh"
    script.parent.mkdir()
    script.touch()
    env = {"TMPDIR": str(outer), "HOME": str(tmp_path / "nohome")}
    unit_tmp, _info, _argv = gh.give_unit_tmp(
        UNIT, ["bash", str(script)], env, gh.MODE_SCOPE, run=_ok
    )
    assert unit_tmp is not None
    assert os.readlink(unit_tmp.folder / "staged") == f"{outer}/staged"
    assert gh.end_unit_tmp(unit_tmp) is True


def test_the_entry_gives_the_command_the_callers_limits_groups_user_and_umask() -> None:
    """The entry runs as root; here its system calls are recorded instead of made, so the rule holds on any host."""
    spec = {
        "folder": "/data/u-0123456789ab",
        "views": [["/run/view/tmp", "/tmp"]],
        "uid": 1234,
        "gid": 2345,
        "groups": [2345, 999],
        "umask": 0o002,
        "rlimits": [["RLIMIT_NOFILE", 777, 888]],
        "argv": ["true", "x"],
    }
    calls: list[tuple[object, ...]] = []

    def record(name: str) -> object:
        return lambda *args: calls.append((name, *args))

    fake_os = SimpleNamespace(
        getppid=lambda: 100,
        fsencode=os.fsencode,
        makedirs=lambda *_args, **_kwargs: None,
        path=SimpleNamespace(ismount=lambda _p: True),
        strerror=os.strerror,
        setgroups=record("setgroups"),
        setgid=record("setgid"),
        setuid=record("setuid"),
        umask=record("umask"),
        execvpe=record("execvpe"),
    )
    modules = {
        "os": fake_os,
        "ctypes": SimpleNamespace(
            CDLL=lambda *_args, **_kwargs: SimpleNamespace(mount=lambda *_args: 0),
            get_errno=lambda: 0,
        ),
        "resource": SimpleNamespace(
            RLIMIT_NOFILE="nofile", setrlimit=record("setrlimit")
        ),
        "json": json,
        "sys": sys,
    }
    environ = b"A=1\0" + gh.ENTER_ENV.encode() + b"=" + json.dumps(spec).encode()
    scope = dict(vars(builtins))
    scope["__import__"] = lambda name, *_args, **_kwargs: modules[name]
    scope["open"] = lambda *_args, **_kwargs: io.BytesIO(environ)
    exec(gh._ENTER_SRC, {"__builtins__": scope})
    assert calls == [
        ("setrlimit", "nofile", (777, 888)),
        ("setgroups", [2345, 999]),
        ("setgid", 2345),
        ("setuid", 1234),
        ("umask", 0o002),
        ("execvpe", "true", ["true", "x"], {b"A": b"1"}),
    ]


def test_the_entry_is_told_the_callers_groups_umask_and_limits() -> None:
    before = os.umask(0o002)
    try:
        spec = json.loads(gh.enter_spec(Path("/data/u-0123456789ab"), ["true"]))
    finally:
        os.umask(before)
    assert (spec["umask"], spec["uid"], spec["gid"]) == (
        0o002,
        os.getuid(),
        os.getgid(),
    )
    assert spec["groups"] == os.getgroups()
    assert ["RLIMIT_NOFILE", *resource.getrlimit(resource.RLIMIT_NOFILE)] in spec[
        "rlimits"
    ]


# ---- live: the guard program itself, on a Linux host with a user manager and a passwordless sudo ----


def _can_mount() -> bool:
    if not sys.platform.startswith("linux") or not shutil.which("sudo"):
        return False
    done = subprocess.run(
        ["sudo", "-n", "unshare", "--mount", "true"],
        capture_output=True,
        check=False,
        timeout=30,
    )
    return done.returncode == 0


live = pytest.mark.skipif(
    not _can_mount(), reason="needs Linux and a passwordless sudo"
)


@pytest.fixture
def data() -> Iterator[Path]:
    """A declared root outside /tmp, with a home of its own so the host's own declaration is not read."""
    # The account's home, not $HOME: the suite points $HOME under pytest's temporary folder, which may lie under /tmp,
    # and a root there is no declaration.
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    base = home / ".local" / "state" / f"lane-guard-tmp-test-{uuid.uuid4().hex[:8]}"
    (base / "root").mkdir(parents=True)
    _declare(base / "home", str(base / "root"))
    yield base
    shutil.rmtree(base, ignore_errors=True)


def _popen(
    data: Path, name: str, script: str, *, source: str = SOURCE, kind: str = "tests"
) -> subprocess.Popen[str]:
    program = data / f"guard-{uuid.uuid4().hex[:6]}.py"
    program.write_text(source, encoding="utf-8")
    env = {**os.environ, "HOME": str(data / "home")}
    env.pop("TMPDIR", None)
    return subprocess.Popen(
        [sys.executable, str(program), "run", "--unit", f"onexlane-{data.name[-8:]}-{name}", "--runtime-s", "120",
         "--kind", kind, "--", "bash", "-c", script],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip


def _end(process: subprocess.Popen[str]) -> tuple[int, str, dict[str, object]]:
    out, err = process.communicate(timeout=90)
    last = [ln for ln in err.splitlines() if ln.startswith("LANE-GUARD-END ")]
    assert last, err[-600:]
    return process.returncode, out, json.loads(last[-1][len("LANE-GUARD-END ") :])


def _without(line: str, instead: str) -> str:
    assert SOURCE.count(line) == 1, line
    return SOURCE.replace(line, instead)


def _wait_for(path: Path) -> None:
    for _ in range(300):
        if path.exists():
            return
        time.sleep(0.1)
    raise AssertionError(f"{path} never appeared")


NO_BIND = ("    bind(spec['folder'], real)\n", "    pass\n")
AS_TIMEOUT = ('        and facts.get("memory_controller")\n', "        and False\n")


@live
@pytest.mark.parametrize("fault", [None, NO_BIND])
@pytest.mark.parametrize("top", ["/tmp", "/var/tmp"])
@pytest.mark.parametrize("mode", [gh.MODE_SCOPE, gh.MODE_TIMEOUT])
def test_a_literal_system_temp_path_lands_on_the_data_disk(
    data: Path, top: str, fault: tuple[str, str] | None, mode: str
) -> None:
    name = f"literal-{uuid.uuid4().hex}"
    script = f"echo x > {top}/{name}; test -e $TMPDIR/{name}; echo in-folder=$?; exit 7"
    source = _without(*AS_TIMEOUT) if mode == gh.MODE_TIMEOUT else SOURCE
    if fault:
        assert source.count(fault[0]) == 1
        source = source.replace(*fault)
    try:
        rc, out, end = _end(_popen(data, "a", script, source=source))
        assert rc == 7
        assert end["mode"] == mode
        assert end["tmp_removed"] is True
        assert Path(top, name).exists() is (fault is not None)
        assert out.strip() == ("in-folder=1" if fault else "in-folder=0")
    finally:
        Path(top, name).unlink(missing_ok=True)


NO_COMMAND_WORDS = (
    'prepare_unit_tmp(unit, root, command, env.get("TMPDIR", ""))',
    'prepare_unit_tmp(unit, root, [], env.get("TMPDIR", ""))',
)


@live
@pytest.mark.parametrize("fault", [False, True])
def test_a_script_staged_under_tmp_and_named_as_a_command_word_runs(
    data: Path, fault: bool
) -> None:
    staged = Path("/tmp") / f"staged-{uuid.uuid4().hex}"
    staged.mkdir()
    script = staged / "run.sh"
    source = _without(*NO_COMMAND_WORDS) if fault else SOURCE
    try:
        script.write_text("#!/bin/sh\necho ran\n", encoding="utf-8")
        script.chmod(0o755)
        rc, out, _ = _end(_popen(data, "staged", str(script), source=source))
        assert (rc == 0 and out.strip() == "ran") is not fault
    finally:
        script.unlink(missing_ok=True)
        staged.rmdir()


ONE_FOLDER = ("hashlib.sha256(unit.encode())", "hashlib.sha256(unit[:9].encode())")
NO_LOCK = ("    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n", "")


@live
@pytest.mark.parametrize("fault", [False, True])
def test_two_units_do_not_see_each_others_files(data: Path, fault: bool) -> None:
    source = _without(*ONE_FOLDER).replace(*NO_LOCK) if fault else SOURCE
    first = _popen(
        data, "one", f"echo x > /tmp/mine; touch {data}/up; sleep 6", source=source
    )
    _wait_for(data / "up")
    _, out, _ = _end(
        _popen(data, "two", "ls /tmp/mine 2>/dev/null; true", source=source)
    )
    assert out.strip() == ("/tmp/mine" if fault else "")
    _end(first)


@live
@pytest.mark.parametrize("fault", [False, True])
def test_a_lock_shared_with_the_host_still_holds(data: Path, fault: bool) -> None:
    lock = Path("/tmp") / f"uv-{uuid.uuid4().hex[:16]}.lock"
    source = _without('    "uv-*.lock",', '    "none",') if fault else SOURCE
    try:
        with lock.open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            _, out, _ = _end(
                _popen(
                    data,
                    "lock",
                    f"flock -n {lock} echo taken || echo refused",
                    source=source,
                )
            )
        assert out.strip() == ("taken" if fault else "refused")
    finally:
        lock.unlink(missing_ok=True)


NO_REMOVE = ("    tmp_removed = end_unit_tmp(unit_tmp)\n", "    tmp_removed = None\n")


@live
@pytest.mark.parametrize("fault", [False, True])
def test_the_folder_goes_with_the_unit_also_what_root_left_in_it(
    data: Path, fault: bool
) -> None:
    source = _without(*NO_REMOVE) if fault else SOURCE
    script = "sudo -n mkdir -p /tmp/r/d; sudo -n touch /tmp/r/d/f; mkdir /tmp/ro; touch /tmp/ro/f; chmod 500 /tmp/ro"
    _end(_popen(data, "gone", script, source=source))
    left = list((data / "root").iterdir())
    assert bool(left) is fault
    if fault:
        subprocess.run(
            ["sudo", "-n", "rm", "-rf", "--", str(data / "root")], check=True
        )


@live
def test_a_stopped_engine_is_told_first_and_its_folder_goes(data: Path) -> None:
    script = (
        f"trap 'echo told; exit 5' INT; touch {data}/up; while :; do sleep 0.2; done"
    )
    process = _popen(data, "stop", script, kind="lane")
    _wait_for(data / "up")
    process.send_signal(signal.SIGTERM)
    rc, out, end = _end(process)
    assert (rc, out.strip(), end["stop_phase"]) == (5, "told", "notice")
    assert end["tmp_removed"] is True
    assert list((data / "root").iterdir()) == []


# Each notice is written by its handler at once: a command ended before its last line still leaves what it was told.
COUNT = (
    "import os,signal,time,pathlib\n"
    "got=[]\n"
    "fd=os.open({told!r}, os.O_WRONLY | os.O_CREAT | os.O_APPEND)\n"
    "signal.signal(signal.SIGINT, lambda *a: (got.append(1), os.write(fd, b'.')))\n"
    "pathlib.Path({up!r}).touch()\n"
    "while not got: time.sleep(0.01)\n"
    "time.sleep(1)\n"
    "print('reported')\n"
)
TOLD_TWICE = (
    "_send_notice(proc.pid, mode, unit_tmp is not None)",
    "_signal_group(proc.pid, signal.SIGINT)",
)


@live
@pytest.mark.parametrize("fault", [False, True])
@pytest.mark.parametrize("mode", [gh.MODE_SCOPE, gh.MODE_TIMEOUT])
def test_the_stop_notice_reaches_the_command_once_past_sudo(
    data: Path, mode: str, fault: bool
) -> None:
    source = _without(*AS_TIMEOUT) if mode == gh.MODE_TIMEOUT else SOURCE
    if fault:
        assert source.count(TOLD_TWICE[0]) == 1
        source = source.replace(*TOLD_TWICE)
    turns = []
    for turn in range(4):
        up = data / f"up{turn}"
        script = data / f"count{turn}.py"
        told = data / f"told{turn}"
        script.write_text(COUNT.format(up=str(up), told=str(told)), encoding="utf-8")
        process = _popen(
            data,
            f"told{turn}",
            f"exec {sys.executable} {script}",
            source=source,
            kind="lane",
        )
        _wait_for(up)
        process.send_signal(signal.SIGTERM)
        rc, out, end = _end(process)
        assert end["mode"] == mode
        turns.append((len(told.read_bytes()), rc, out.strip()))
    assert (max(n for n, _, _ in turns) > 1) is fault, turns
    if not fault:  # told once, and given the time to report
        assert turns == [(1, 0, "reported")] * len(turns), turns


@live
def test_a_killed_guards_folder_is_swept_by_the_next_unit(data: Path) -> None:
    process = _popen(data, "killed", f"touch {data}/up; sleep 300")
    _wait_for(data / "up")
    process.kill()
    process.wait(timeout=30)  # its command lives on and holds the pipes
    unit = f"onexlane-{data.name[-8:]}-killed"
    marker = next((data / "root").glob("*.unit"))
    os.utime(marker, (time.time() - 600, time.time() - 600))
    _end(_popen(data, "early", "true"))
    assert marker.exists()  # its command still runs, so its folder stays
    gh.reap_unit(unit)
    _end(_popen(data, "later", "true"))
    assert list((data / "root").iterdir()) == []
