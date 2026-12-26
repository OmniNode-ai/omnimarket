# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk write history recorder (OMN-28167): unit counters, slow synced writes and their settings."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_observability_install_effect.handlers.write_history import (
    SlowSync,
    collect_unit_writes,
    container_names,
    device_names,
    parse_slow_sync,
    render_textfile,
    slow_sync_program,
    write_textfile,
)

pytestmark = pytest.mark.unit

CONTAINER = "b" * 64


def _cgroup(root: Path, relative: str, stat: str) -> None:
    (root / relative).mkdir(parents=True, exist_ok=True)
    (root / relative / "io.stat").write_text(stat, encoding="ascii")


def test_units_are_read_with_disk_and_container_names(tmp_path: Path) -> None:
    root, logs = tmp_path / "cgroup", tmp_path / "pods"
    logs.mkdir()
    (logs / f"web-1_ns_app-{CONTAINER}.log").touch()
    _cgroup(root, ".", "8:0 wbytes=999 wios=9\n")
    _cgroup(root, "system.slice/a.service", "8:0 rbytes=1 wbytes=4096 wios=2\n")
    _cgroup(root, "system.slice/idle.service", "8:0 rbytes=0 wbytes=0 wios=0\n")
    _cgroup(root, "system.slice/reader.service", "8:0 rbytes=512 wbytes=0 rios=3\n")
    _cgroup(
        root,
        f"kubepods.slice/cri-containerd-{CONTAINER}.scope",
        "8:0 wbytes=10 wios=1\n",
    )
    devices = device_names("   8       0 sda 1 2 3\n")

    found = collect_unit_writes(root, devices, container_names(logs))

    assert {w.unit: w.bytes_read for w in found}["system.slice/reader.service"] == 512
    assert {(w.unit, w.device, w.bytes_written, w.writes) for w in found} == {
        ("system.slice/a.service", "sda", 4096, 2),
        ("pod/ns/web-1/app", "sda", 10, 1),
        ("system.slice/reader.service", "sda", 0, 0),
    }


def test_a_probe_line_names_the_waiter() -> None:
    line = f"SLOWSYNC ms=1500 pid=7 comm=git cgroup=unified:/system.slice/docker-{'a' * 64}.scope\n"

    assert parse_slow_sync(line, {}) == SlowSync(
        1500, 7, "git", f"system.slice/docker-{'a' * 12}.scope"
    )
    assert parse_slow_sync("Attaching 4 probes...\n", {}) is None


def test_the_limit_is_the_callers() -> None:
    assert "if ($ms > 2500)" in slow_sync_program(2500)


def test_textfile_is_written_whole_and_says_when_the_probe_stopped(
    tmp_path: Path,
) -> None:
    text = render_textfile([], {("u.service", 'a"b'): (2, 1800)}, probe_running=False)
    write_textfile(tmp_path, text)

    assert [p.name for p in tmp_path.iterdir()] == ["onex_write_history.prom"]
    assert 'onex_slow_sync_total{unit="u.service",comm="a\\"b"} 2' in text
    assert "onex_slow_sync_probe_running 0" in text
