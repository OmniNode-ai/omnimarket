# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28657 -- a unit ended at its time limit leaves no process of its command
running, run through the real runner on a local repository."""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import time
import uuid
from pathlib import Path

import pytest

import omnimarket.nodes.node_lane_guard_unit_effect as lane_guard
from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
    handler_lab_work_unit_effect as handler_module,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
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
