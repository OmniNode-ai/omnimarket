# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28657 -- a unit ended at its time limit leaves no process of its command
running, run through the real runner on a local repository."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

import omnimarket.nodes.node_lane_guard_unit_effect as lane_guard
from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
    handler_lab_work_unit_effect as handler_module,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkTimeLimitStop,
)
from tests.nodes.node_lab_work_unit_effect import test_output_facts_runner as runner

pytestmark = pytest.mark.unit

# The local repository the runner fetches from.
origin = runner.origin

# Records its own pid under the folder it is given, then outlives any limit here.
_SLEEPER = (
    "import os, pathlib, signal, sys, time\n"
    "if 'deaf' in sys.argv: signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "pathlib.Path(sys.argv[1], str(os.getpid())).touch()\n"
    "time.sleep(120)\n"
)


def _command(pids: Path, *flags: str) -> str:
    """A command with a child in its own session and one whose parent has gone."""
    child = [sys.executable, "-c", _SLEEPER, str(pids), *flags]
    orphaner = (
        "import subprocess; "
        f"subprocess.Popen({child!r}, start_new_session=True, "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
    )
    return (
        "import subprocess, sys, time\n"
        f"subprocess.Popen({child!r}, start_new_session=True)\n"
        f"subprocess.run([sys.executable, '-c', {orphaner!r}])\n"
        "time.sleep(120)\n"
    )


def _running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _survivors(pids: Path) -> list[int]:
    """The recorded processes still running, ended here so a failure leaves none."""
    recorded = [int(entry.name) for entry in pids.iterdir()]
    assert len(recorded) == 2, f"both children must have started: {recorded}"
    time.sleep(0.2)
    alive = [pid for pid in recorded if _running(pid)]
    for pid in alive:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    return alive


def test_time_limit_stops_children_that_left_the_session(
    origin: tuple[Path, str],
) -> None:
    root, sha = origin
    pids = root / "pids"
    pids.mkdir()
    request = runner.unit(sha, _command(pids), timeout_seconds=5)

    receipt = runner.executor(root).run(request, "h1")

    assert receipt.status == EnumLabWorkUnitStatus.TIMED_OUT
    assert _survivors(pids) == []
    assert not (root / "work" / "runs" / request.work_unit_id).exists()


def test_time_limit_stops_children_that_ignore_the_first_signal(
    origin: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, sha = origin
    pids = root / "pids"
    pids.mkdir()
    short = handler_module.load_time_limit_stop().model_copy(
        update={"grace_seconds": 1.0}
    )
    monkeypatch.setattr(handler_module, "load_time_limit_stop", lambda: short)

    runner.executor(root).run(
        runner.unit(sha, _command(pids, "deaf"), timeout_seconds=5), "h1"
    )

    assert _survivors(pids) == []


def test_time_limit_stops_children_of_a_guard_and_keeps_its_end_line(
    origin: tuple[Path, str],
) -> None:
    root, sha = origin
    pids = root / "pids"
    pids.mkdir()
    guard = Path(lane_guard.__file__).parent / "runtime_lane_guard_host.py"
    argv = [
        sys.executable,
        str(guard),
        "run",
        "--unit",
        f"onexlane-test-timelimit-{uuid.uuid4().hex[:8]}",
        "--runtime-s",
        "120",
        "--mem-bytes",
        "1073741824",
        "--kind",
        "tests",
        "--",
        sys.executable,
        "-c",
        _command(pids),
    ]

    receipt = runner.executor(root, ceiling=runner.ceiling()).run(
        runner.unit(sha, argv=argv, timeout_seconds=10, receipt_output_bytes=100_000),
        "h1",
    )

    assert receipt.status == EnumLabWorkUnitStatus.TIMED_OUT
    assert "LANE-GUARD-END" in receipt.output_tail
    assert _survivors(pids) == []


# Says it was told to stop before it ends.
_HEEDING = (
    "import os, pathlib, signal, sys, time\n"
    "def told(*_):\n"
    "    pathlib.Path(sys.argv[2]).touch()\n"
    "    sys.exit(0)\n"
    "signal.signal(signal.SIGTERM, told)\n"
    "pathlib.Path(sys.argv[1], str(os.getpid())).touch()\n"
    "time.sleep(120)\n"
)


def _with_child(script: str, *args: str, env: str = "None") -> str:
    """A command that stays up beside one child in a session of its own."""
    child = [sys.executable, "-c", script, *args]
    return (
        "import subprocess, time\n"
        f"subprocess.Popen({child!r}, start_new_session=True, env={env})\n"
        "time.sleep(120)\n"
    )


def _end_recorded(pids: Path) -> list[int]:
    """The one recorded child if it is still running, ended here."""
    (entry,) = pids.iterdir()
    pid = int(entry.name)
    time.sleep(0.2)
    if not _running(pid):
        return []
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)
    return [pid]


def test_time_limit_stops_children_that_cleared_their_environment(
    origin: tuple[Path, str],
) -> None:
    root, sha = origin
    pids = root / "pids"
    pids.mkdir()
    command = _with_child(_SLEEPER, str(pids), env="{}")

    runner.executor(root).run(runner.unit(sha, command, timeout_seconds=5), "h1")

    assert _end_recorded(pids) == []


def test_time_limit_stops_children_outside_the_group_after_telling_them(
    origin: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, sha = origin
    pids = root / "pids"
    pids.mkdir()
    warned = root / "warned"
    short = handler_module.load_time_limit_stop().model_copy(
        update={"grace_seconds": 10.0}
    )
    monkeypatch.setattr(handler_module, "load_time_limit_stop", lambda: short)
    command = _with_child(_HEEDING, str(pids), str(warned))

    receipt = runner.executor(root).run(
        runner.unit(sha, command, timeout_seconds=5), "h1"
    )

    assert warned.exists(), "the child was killed without being told first"
    assert receipt.duration_seconds < 5 + short.grace_seconds
    assert _end_recorded(pids) == []


def test_time_limit_stops_children_of_a_unit_over_its_file_budget(
    origin: tuple[Path, str],
) -> None:
    root, sha = origin
    pids = root / "pids"
    pids.mkdir()
    child = [sys.executable, "-c", _SLEEPER, str(pids)]
    command = (
        "import os, pathlib, subprocess, time\n"
        f"subprocess.Popen({child!r}, start_new_session=True)\n"
        f"while not os.listdir({str(pids)!r}): time.sleep(0.05)\n"
        "for n in range(20): pathlib.Path(os.environ['TMPDIR'], str(n)).touch()\n"
        "time.sleep(120)\n"
    )

    receipt = runner.executor(root).run(
        runner.unit(sha, command, timeout_seconds=60), "h1", file_entry_budget=10
    )

    assert receipt.status == EnumLabWorkUnitStatus.INFRA_ERROR
    assert "file-entry-budget-exceeded" in receipt.detail
    assert _end_recorded(pids) == []


_REAL_SCAN = handler_module._unit_processes

# Says it is up, then ends half a second after it is told to.
_SLOW_TO_END = (
    "import pathlib, signal, sys, time\n"
    "def told(*_):\n"
    "    time.sleep(0.5)\n"
    "    pathlib.Path(sys.argv[2]).touch()\n"
    "    sys.exit(0)\n"
    "signal.signal(signal.SIGTERM, told)\n"
    "pathlib.Path(sys.argv[1]).touch()\n"
    "time.sleep(120)\n"
)
_DEAF = (
    "import pathlib, signal, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "pathlib.Path(sys.argv[1]).touch()\n"
    "time.sleep(120)\n"
)


@contextlib.contextmanager
def _process(script: str, *args: str) -> Iterator[subprocess.Popen[bytes]]:
    """One process leading its own group, with no environment."""
    process = subprocess.Popen(
        [sys.executable, "-c", script, *args], env={}, start_new_session=True
    )
    try:
        yield process
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + 20
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.02)


def _limits(monkeypatch: pytest.MonkeyPatch, grace: float, poll: float) -> None:
    short = ModelLabWorkTimeLimitStop(grace_seconds=grace, poll_seconds=poll)
    monkeypatch.setattr(handler_module, "load_time_limit_stop", lambda: short)


def _no_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host with no /proc: the scan finds nothing."""

    def nothing(
        marker: bytes, known: dict[int, str], group: int | None = None
    ) -> dict[int, tuple[str, int]]:
        return {}

    monkeypatch.setattr(handler_module, "_unit_processes", nothing)


def test_time_limit_stops_children_found_by_group_or_earlier_scan_only() -> None:
    marker = b"LAB_WORK_UNIT_ID=nobody"
    with _process("import time; time.sleep(120)") as process:
        pid = process.pid
        by_group = handler_module._unit_processes(marker, {}, group=pid)
        start, group = by_group[pid]
        assert group == pid
        assert pid in handler_module._unit_processes(marker, {pid: start})
        assert pid not in handler_module._unit_processes(marker, {pid: "0"})
        assert pid not in handler_module._unit_processes(marker, {})


def test_time_limit_stops_children_but_never_the_runner_or_the_dead() -> None:
    marker = b"LAB_WORK_UNIT_ID=nobody"
    own = handler_module._unit_processes(marker, {}, group=os.getpgrp())
    assert os.getpid() not in own
    with _process("pass") as process:
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
        found = handler_module._unit_processes(marker, {}, group=process.pid)
        assert found == {}


def test_time_limit_stops_children_and_remembers_one_found_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans = iter([{}, {999_999_999: ("7", 999_999_999)}])
    remembered: list[dict[int, str]] = []

    def scan(marker: bytes, known: dict[int, str], group: int | None = None) -> object:
        remembered.append(dict(known))
        return next(scans, {})

    _limits(monkeypatch, grace=5, poll=0.05)
    monkeypatch.setattr(handler_module, "_unit_processes", scan)
    with _process("import time; time.sleep(120)") as process:
        handler_module.HandlerLabWorkUnitEffect.stop_unit(process, "lw-x")

    assert remembered[2] == {999_999_999: "7"}


@pytest.mark.parametrize("error", [ProcessLookupError, PermissionError])
def test_time_limit_stops_children_past_one_it_cannot_signal(
    error: type[OSError], monkeypatch: pytest.MonkeyPatch
) -> None:
    tried: list[int] = []

    def refuse(pid: int, signum: int) -> None:
        tried.append(pid)
        raise error

    monkeypatch.setattr(os, "kill", refuse)

    handler_module._send([11, 12], signal.SIGTERM)

    assert tried == [11, 12]


def test_time_limit_stops_children_of_a_unit_that_already_ended() -> None:
    process = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    process.wait()

    handler_module.HandlerLabWorkUnitEffect.stop_unit(process, "lw-ended")

    assert process.returncode == 0


def test_time_limit_stops_children_with_no_proc_after_the_leader_has_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limits(monkeypatch, grace=10, poll=0.05)
    _no_proc(monkeypatch)
    ready, ended = tmp_path / "ready", tmp_path / "ended"
    with _process(_SLOW_TO_END, str(ready), str(ended)) as process:
        _wait_for(ready)
        handler_module.HandlerLabWorkUnitEffect.stop_unit(process, "lw-x")

    assert ended.exists(), "the leader was killed before it could end by itself"


def test_time_limit_stops_children_with_no_proc_at_the_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limits(monkeypatch, grace=3, poll=0.05)
    _no_proc(monkeypatch)
    ready = tmp_path / "ready"
    with _process(_DEAF, str(ready)) as process:
        _wait_for(ready)
        began = time.monotonic()
        handler_module.HandlerLabWorkUnitEffect.stop_unit(process, "lw-x")

    assert time.monotonic() - began < 5
    assert process.returncode == -signal.SIGKILL


def test_time_limit_stops_children_with_no_proc_left_in_the_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limits(monkeypatch, grace=10, poll=0.05)
    _no_proc(monkeypatch)
    ready = tmp_path / "ready"
    child = [sys.executable, "-c", _DEAF, str(ready)]
    leader = f"import subprocess, time; subprocess.Popen({child!r}); time.sleep(120)"
    with _process(leader) as process:
        _wait_for(ready)
        handler_module.HandlerLabWorkUnitEffect.stop_unit(process, "lw-x")
        time.sleep(0.2)
        left = _REAL_SCAN(b"LAB_WORK_UNIT_ID=nobody", {}, group=process.pid)

    assert left == {}


def test_time_limit_stops_children_and_reaps_the_leader_when_it_gives_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One look, then the time is up: only the last kill and wait are left.
    _limits(monkeypatch, grace=0.1, poll=0.5)
    _no_proc(monkeypatch)
    ready = tmp_path / "ready"
    with _process(_DEAF, str(ready)) as process:
        _wait_for(ready)
        handler_module.HandlerLabWorkUnitEffect.stop_unit(process, "lw-x")

        assert process.returncode == -signal.SIGKILL


@pytest.mark.parametrize(
    "fields",
    [
        {"grace_seconds": 0, "poll_seconds": 1},
        {"grace_seconds": 1, "poll_seconds": 0},
        {"grace_seconds": 1, "poll_seconds": 1, "extra": 1},
    ],
)
def test_time_limit_stops_children_only_with_a_usable_declaration(
    fields: dict[str, int],
) -> None:
    with pytest.raises(ValidationError):
        ModelLabWorkTimeLimitStop.model_validate(fields)
