# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane command that ends on its own leaves its detached children a bounded time to finish (OMN-28763).

An engine's session-end hook hands its work to a detached process and returns at once, so the engine exits while
that process is still running. The guard kills whatever carries the unit's tag; it first waits for it to finish.
"""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from omnimarket.nodes.node_lane_guard_unit_effect import (
    runtime_lane_guard_host as host,
)

NO_SYSTEMD = {
    "linux": True,
    "systemd_ok": False,
    "controllers": [],
    "memory_controller": False,
    "timeout": False,
    "prlimit": False,
    "linger": "no",
}

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/environ").exists(),
    reason="the unit tag is read from /proc",
)


def _run_leaving_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    child_s: float,
    kind: str = "lane",
    stop_notice_s: float = host.STOP_NOTICE_S,
) -> tuple[int, Path, float]:
    """Run a command that detaches a child and exits; the child writes ``marker`` after ``child_s``."""
    monkeypatch.setattr(host, "gather_facts", lambda: dict(NO_SYSTEMD))
    marker = tmp_path / "marker"
    child = (
        f"import time; time.sleep({child_s}); open({str(marker)!r}, 'w').write('done')"
    )
    parent = (
        "import subprocess, sys; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session=True, "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
    )
    limits = host.Limits(60, 512 * 1024**2, 100, kind=kind)
    started = time.monotonic()
    rc = host.run_guarded(
        f"onexlane-settle-{tmp_path.name}",
        limits,
        [sys.executable, "-c", parent],
        stop_notice_s=stop_notice_s,
    )
    return rc, marker, time.monotonic() - started


def test_detached_child_of_a_clean_lane_finishes_before_the_reap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, marker, _ = _run_leaving_child(tmp_path, monkeypatch, 1.0)
    assert rc == 0
    assert marker.read_text() == "done"


def test_a_child_that_outlives_the_bound_is_still_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, marker, waited = _run_leaving_child(
        tmp_path, monkeypatch, 30.0, stop_notice_s=1.0
    )
    assert rc == 0
    assert waited < 20
    assert not marker.exists()


def test_a_tests_run_gets_no_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, marker, _ = _run_leaving_child(tmp_path, monkeypatch, 5.0, kind="tests")
    assert rc == 0
    time.sleep(6)
    assert not marker.exists()


def test_one_empty_reading_does_not_end_the_wait() -> None:
    """A reading can miss a process born while it was read, whose parent has since exited."""
    member = host.Proc(999999, 1, 0.0, 0, "child", "onexlane-x", None)
    readings = [[], [member], [], [], [], []]
    taken: list[int] = []

    def read_table() -> list[host.Proc]:
        taken.append(1)
        return readings[len(taken) - 1]

    host.reap_unit(
        "onexlane-x",
        run=lambda *a, **_: subprocess.CompletedProcess(a, 1),
        read_table=read_table,
        settle_s=5.0,
    )
    # five readings in the wait (the last three empty), then the one the reap kills from
    assert len(taken) == len(readings)
