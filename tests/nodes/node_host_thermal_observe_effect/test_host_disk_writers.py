# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Disk writer observation: fake block, cgroup and proc trees, series rotation."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_thermal_observe_effect.handlers.handler_host_disk_writers import (
    HandlerHostDiskWriters,
    disk_writers_pass,
)
from omnimarket.nodes.node_host_thermal_observe_effect.models.model_host_disk_writers import (
    ModelHostDiskWritersReading,
    ModelHostDiskWritersRequest,
)

pytestmark = pytest.mark.unit


def put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def host(
    root: Path, disk: int, top: int, child: int, procs: dict[int, tuple[int, str]]
) -> None:
    put(root / "block/nvme0n1/device/model", "x")
    put(root / "block/nvme0n1/dev", "259:3\n")
    put(root / "block/nvme0n1/stat", f"1 2 3 4 5 6 {disk} 8 9 10 11\n")
    put(root / "block/loop0/dev", "7:0\n")
    put(root / "block/loop0/stat", "1 2 3 4 5 6 999999 8\n")
    put(
        root / "cg/system.slice/io.stat",
        f"259:3 rbytes=1 wbytes={top} rios=1 wios=1\n7:0 wbytes=5\n",
    )
    put(
        root / "cg/system.slice/k3s.service/io.stat", f"259:3 rbytes=1 wbytes={child}\n"
    )
    put(root / "cg/system.slice/k3s.service/cgroup.procs", "11\n")
    put(root / "proc/11/comm", "k3s\n")
    for pid, (written, comm) in procs.items():
        put(
            root / f"proc/{pid}/io",
            f"rchar: 1\nwrite_bytes: {written}\ncancelled_write_bytes: 0\n",
        )
        put(
            root / f"proc/{pid}/stat",
            f"{pid} ({comm}) S " + " ".join(["0"] * 18) + " 777 0\n",
        )
        put(root / f"proc/{pid}/cgroup", "0::/user.slice/lane.service\n")
        put(root / f"proc/{pid}/comm", comm + "\n")


def _handler() -> HandlerHostDiskWriters:
    return HandlerHostDiskWriters()


def _request(
    root: Path, *, dry_run: bool = False, series_max_bytes: int = 100000
) -> ModelHostDiskWritersRequest:
    return ModelHostDiskWritersRequest(
        host="h",
        state_dir=root / "state",
        dry_run=dry_run,
        cgroup_root=root / "cg",
        proc_root=root / "proc",
        block_root=root / "block",
        sector_bytes=512,
        writers_kept=5,
        commands_kept=3,
        series_max_bytes=series_max_bytes,
    )


def _two_readings(
    root: Path, series_max_bytes: int = 100000
) -> tuple[ModelHostDiskWritersReading, ModelHostDiskWritersReading]:
    handler = _handler()
    request = _request(root, series_max_bytes=series_max_bytes)
    host(root, 100, 1000, 600, {50: (10, "bash"), 51: (20, "pytest")})
    first = handler.handle(request)
    host(root, 300, 9000, 2600, {50: (40, "bash"), 51: (5020, "pytest")})
    second = handler.handle(request)
    return first, second


def test_first_reading_has_no_previous(tmp_path: Path) -> None:
    handler = _handler()
    host(tmp_path, 100, 1000, 600, {50: (10, "bash"), 51: (20, "pytest")})
    first = handler.handle(_request(tmp_path))
    assert first.interval_s is None
    assert not first.cgroups
    assert "no previous reading" in first.errors


def test_second_reading_reports_disks_cgroups_and_processes(tmp_path: Path) -> None:
    _, second = _two_readings(tmp_path)
    assert [(d.name, d.bytes_written) for d in second.disks] == [("nvme0n1", 200 * 512)]
    assert [(c.name, c.bytes_written) for c in second.cgroups] == [
        ("system.slice", 6000),
        ("system.slice/k3s.service", 2000),
    ]
    assert second.cgroups[1].commands == ("k3s",)
    assert [(p.name, p.bytes_written, p.commands) for p in second.processes] == [
        ("user.slice/lane.service", 5030, ("pytest", "bash"))
    ]
    rows = (tmp_path / "state/disk_writers.jsonl").read_text().splitlines()
    assert len(rows) == 2
    assert json.loads(rows[1])["processes"][0]["name"] == "user.slice/lane.service"


def test_series_rotates_when_it_exceeds_the_limit(tmp_path: Path) -> None:
    _two_readings(tmp_path, series_max_bytes=1)
    assert (tmp_path / "state/disk_writers.jsonl.1").is_file()
    assert len((tmp_path / "state/disk_writers.jsonl").read_text().splitlines()) == 1


def test_a_process_whose_io_file_is_absent_is_skipped_without_error(
    tmp_path: Path,
) -> None:
    handler = _handler()
    request = _request(tmp_path)
    host(tmp_path, 100, 1000, 600, {50: (10, "bash"), 51: (20, "pytest")})
    handler.handle(request)
    host(tmp_path, 300, 9000, 2600, {50: (40, "bash"), 51: (5020, "pytest")})
    (tmp_path / "proc/51/io").unlink()
    second = handler.handle(request)
    assert second.errors == ()
    assert [(p.name, p.bytes_written) for p in second.processes] == [
        ("user.slice/lane.service", 10)
    ]


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    handler = _handler()
    host(tmp_path, 100, 1000, 600, {50: (10, "bash")})
    handler.handle(_request(tmp_path, dry_run=True))
    assert not (tmp_path / "state").exists()


def test_a_reaped_child_does_not_inflate_the_group_delta(tmp_path: Path) -> None:
    handler = _handler()
    request = _request(tmp_path)
    host(tmp_path, 100, 1000, 600, {50: (10, "bash"), 51: (1000, "pytest")})
    handler.handle(request)
    host(tmp_path, 300, 9000, 2600, {50: (1050, "bash")})
    shutil.rmtree(tmp_path / "proc/51")
    second = handler.handle(request)
    assert [(p.name, p.bytes_written) for p in second.processes] == [
        ("user.slice/lane.service", 40)
    ]


def test_the_pass_takes_its_limits_from_the_contract(tmp_path: Path) -> None:
    state = tmp_path / "state"
    assert disk_writers_pass(_handler(), ["--dry-run", "--state-dir", str(state)]) in (
        0,
        3,
    )
    assert not state.exists()


def test_the_probe_writes_nothing(tmp_path: Path) -> None:
    state = tmp_path / "state"
    assert disk_writers_pass(_handler(), ["--probe", "--state-dir", str(state)]) == 0
    assert not state.exists()


def test_a_pass_without_a_state_dir_returns_2() -> None:
    assert disk_writers_pass(_handler(), []) == 2
