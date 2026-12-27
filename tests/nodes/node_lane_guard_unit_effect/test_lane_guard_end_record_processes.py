# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The end record of a memory kill names the processes that held the memory (OMN-23860 AC4).

The process table is recorded: a ``/proc`` and a scope cgroup written to disk in the shape of a memory kill seen on a
lab host (test runs of eight python processes of about 1 GB each, 156 ``git`` and 78 ``git-upload-pack``
processes, one ``java``). Every process also has a command line and an environment that must never reach the record.
"""

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.lane_closeout.model_lane_guard_end_record import (
    ModelLaneGuardEndRecord,
)
from omnimarket.nodes.node_lane_guard_unit_effect import (
    runtime_lane_guard_host as host,
)

PAGE = os.sysconf("SC_PAGE_SIZE")
MIB = 1024**2
ARGUMENT = "argument-that-must-not-be-recorded"

#: (name, how many, resident bytes of each)
RECORDED = [
    ("python3", 8, 1024 * MIB),
    ("java", 1, 900 * MIB),
    ("git-upload-pack", 78, 8 * MIB),
    ("git", 156, 2 * MIB),
    ("claude", 1, 300 * MIB),
    ("bash", 3, 4 * MIB),
    ("sleep", 1, 1 * MIB),
]
EXPECTED = [
    {"name": "python3", "count": 8, "rss_bytes": 8 * 1024 * MIB},
    {"name": "java", "count": 1, "rss_bytes": 900 * MIB},
    {"name": "git-upload-pack", "count": 78, "rss_bytes": 624 * MIB},
    {"name": "git", "count": 156, "rss_bytes": 312 * MIB},
    {"name": "claude", "count": 1, "rss_bytes": 300 * MIB},
]


def _record_table(
    tmp_path: Path, table: list[tuple[str, int, int]]
) -> tuple[Path, Path]:
    """Write the table as ``<proc>/<pid>/{comm,statm,cmdline,environ}`` and a scope cgroup that lists the pids,
    half of them in a child cgroup."""
    proc_root, cgroup = tmp_path / "proc", tmp_path / "onexlane-fixture-abc.scope"
    pids: list[int] = []
    for name, count, rss in table:
        for _ in range(count):
            pid = 1000 + len(pids)
            pids.append(pid)
            folder = proc_root / str(pid)
            folder.mkdir(parents=True)
            (folder / "comm").write_text(f"{name}\n", encoding="utf-8")
            (folder / "statm").write_text(
                f"999999 {rss // PAGE} 0 0 0 0 0\n", encoding="utf-8"
            )
            (folder / "cmdline").write_bytes(f"{name}\0{ARGUMENT}\0".encode())
            (folder / "environ").write_bytes(f"X={ARGUMENT}\0".encode())
    (cgroup / "child").mkdir(parents=True)
    # 99999 has exited since the cgroup was read: it is skipped, never an error.
    for folder, members in (
        (cgroup, [*pids[::2], 99999]),
        (cgroup / "child", pids[1::2]),
    ):
        (folder / "cgroup.procs").write_text(
            "".join(f"{p}\n" for p in members), encoding="utf-8"
        )
    return proc_root, cgroup


def _record(**over: object) -> dict[str, object]:
    fields: dict[str, Any] = {
        "unit": "onexlane-fixture-abc",
        "lane": "fixture",
        "host": "h000",
        "mode": host.MODE_SCOPE,
        "cause": "oom_kill",
        "rc": -9,
        "signal": 9,
        "mem_peak_bytes": 10,
        "mem_limit_bytes": 10,
        "mem_enforced": True,
        "runtime_s": 3.2,
        "runtime_limit_s": 600,
        "ended_at": "2026-11-11T18:00:00Z",
        "trees": [],
    }
    fields.update(over)
    return host.build_end_record(**fields)


def test_end_record_names_the_largest_processes_of_a_recorded_table(
    tmp_path: Path,
) -> None:
    proc_root, cgroup = _record_table(tmp_path, RECORDED)
    rows = host.unit_process_table(cgroup, str(proc_root))
    assert len(rows) == sum(count for _, count, _ in RECORDED)
    top = host.top_processes(rows)
    assert top == EXPECTED
    record = _record(top_processes=top)
    assert ARGUMENT not in json.dumps(record)
    model = ModelLaneGuardEndRecord.model_validate(record)
    assert [p.model_dump() for p in model.top_processes] == EXPECTED


def test_end_record_the_watch_keeps_the_reading_nearest_the_limit(
    tmp_path: Path,
) -> None:
    """After the kernel kills the large processes the unit is small again: that reading must not replace it."""
    proc_root, cgroup = _record_table(tmp_path, RECORDED)
    watch = host._CgroupWatch(1, "onexlane-fixture-abc", str(proc_root))
    watch._sample(cgroup)
    for pid in range(1000, 1009):  # python3 and java are gone
        (proc_root / str(pid) / "statm").unlink()
    watch._sample(cgroup)
    assert watch.top_processes == EXPECTED


def test_end_record_without_a_reading_has_no_process_list() -> None:
    record = _record()
    assert "top_processes" not in record
    assert ModelLaneGuardEndRecord.model_validate(record).top_processes == ()


@pytest.mark.parametrize(
    ("oom_kills", "command_exit", "listed"), [(1, 1, True), (0, 1, False)]
)
def test_end_record_the_guard_run_writes_the_list_for_a_memory_kill_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    oom_kills: int,
    command_exit: int,
    listed: bool,
) -> None:
    class _Watch:
        def __init__(self, *_: object) -> None:
            self.memory_max, self.peak, self.oom_kills = 10, 10, oom_kills
            self.top_processes = EXPECTED
            self.stop = threading.Event()

        def start(self) -> None:
            pass

        def join(self, timeout: float) -> None:
            pass

    facts = {"linux": True, "controllers": ["memory"], "linger": "yes"}
    monkeypatch.setattr(host, "gather_facts", lambda: facts)
    monkeypatch.setattr(host, "select_mode", lambda _: host.MODE_SCOPE)
    monkeypatch.setattr(host, "scope_argv", lambda _u, _l, command, _n: command)
    monkeypatch.setattr(host, "scope_result", lambda _: None)
    monkeypatch.setattr(host, "reap_unit", lambda *_, **__: {"killed": []})
    monkeypatch.setattr(host, "_CgroupWatch", _Watch)
    settings = {
        "record_dir": str(tmp_path / "records"),
        "worktrees_dir": str(tmp_path / "omni_worktrees"),
        "git_timeout_s": 20,
        "max_trees": 20,
    }
    host.run_guarded(
        "onexlane-fixture-abc",
        host.Limits(30, 64 * MIB, 100),
        [sys.executable, "-c", f"raise SystemExit({command_exit})"],
        "fixture",
        settings,
    )
    record = json.loads(
        (tmp_path / "records" / "onexlane-fixture-abc.json").read_text(encoding="utf-8")
    )
    assert record.get("top_processes") == (EXPECTED if listed else None)
