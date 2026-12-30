# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The uv cache size walk runs with the thread number its row declares, at idle I/O priority (OMN-28167, AC148).

``uv cache size`` reads no environment variable for its walk threads (read on uv 0.13.6: ``RAYON_NUM_THREADS`` and
``TOKIO_WORKER_THREADS`` change nothing). What it reads is the number of CPUs it may run on: one CPU gave 3 walking
threads, two gave 6, four or more gave 12. So a row declares ``size_walk_threads`` and the pass limits the CPUs of the walk.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_host_retention_effect.container.container_host_retention import (
    HOST_RETENTION_SERVICES,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
    load_bounds,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_uv_cache_size_walk import (
    HandlerUvCacheSizeWalk,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    NotFinishedError,
    ProcessUvCache,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
    ModelUvCache,
)
from omnimarket.nodes.node_host_retention_effect.models.model_uv_cache_size_walk import (
    ModelUvCacheSizeWalk,
    ModelUvCacheSizeWalkRequest,
)
from omnimarket.nodes.node_host_retention_effect.protocols.protocol_host_retention_settings import (
    SETTINGS_PROTOCOL,
)
from omnimarket.nodes.node_host_retention_effect.protocols.protocol_uv_cache_size_walk import (
    SIZE_WALK_PROTOCOL,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    NOW,
    FakeUv,
    make_ports,
    overlay_file,
)
from tests.nodes.node_host_retention_effect.test_host_retention_uv_cap import (
    _GIB,
    _uv_cache,
)

pytestmark = pytest.mark.unit


class CountingUv(FakeUv):
    """The unlimited size port, counting its walks."""

    def __init__(self) -> None:
        super().__init__(size=50 * _GIB, after=40 * _GIB)
        self.walks = 0

    def size_bytes(self, uv_binary: str, cache_dir: str, timeout_s: float) -> int:
        self.walks += 1
        return super().size_bytes(uv_binary, cache_dir, timeout_s)


class RecordingWalk:
    """The limited size walk, recording the CPU limit of every walk it is asked for."""

    def __init__(self, error: OSError | None = None) -> None:
        self.walk_cpus: list[int] = []
        self.error = error

    def handle(self, request: ModelUvCacheSizeWalkRequest) -> ModelUvCacheSizeWalk:
        self.walk_cpus.append(request.walk_cpus)
        if self.error is not None:
            raise self.error
        return ModelUvCacheSizeWalk(
            bytes=(50 if len(self.walk_cpus) == 1 else 40) * _GIB
        )


def _pass(
    tmp_path: Path, threads: int | None, walk: RecordingWalk | None = None
) -> tuple[ModelHostRetentionResult, CountingUv, RecordingWalk]:
    path = tmp_path / "uv-cache"
    path.mkdir()
    row = _uv_cache(path)
    if threads is not None:
        row["size_walk_threads"] = threads
    uv = CountingUv()
    walk = walk or RecordingWalk()
    services = {
        SETTINGS_PROTOCOL: HOST_RETENTION_SERVICES.get_service(SETTINGS_PROTOCOL),
        SIZE_WALK_PROTOCOL: walk,
    }
    handler = HandlerHostRetention(
        SimpleNamespace(get_service=services.__getitem__),
        now=lambda: NOW,
        references=ProcessReferences,
        ports=make_ports(uv=uv),
    )
    result = handler.handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, uv_caches=[row]),
        )
    )
    return result, uv, walk


def test_the_contract_states_the_walking_threads_one_cpu_gives() -> None:
    assert load_bounds().uv_size_walk_threads_per_cpu == 3


@pytest.mark.parametrize(("threads", "cpus"), [(3, 1), (4, 1), (6, 2), (11, 3)])
def test_every_size_walk_of_a_declared_row_is_limited_to_the_cpus_of_its_number(
    tmp_path: Path, threads: int, cpus: int
) -> None:
    result, uv, walk = _pass(tmp_path, threads)

    assert result.status == "ok", result
    assert walk.walk_cpus == [cpus, cpus], "before the prune and after it"
    assert uv.walks == 0, "no unlimited walk ran"


def test_a_row_without_the_number_walks_as_before(tmp_path: Path) -> None:
    result, uv, walk = _pass(tmp_path, None)

    assert result.status == "ok", result
    assert (uv.walks, walk.walk_cpus) == (2, [])


@pytest.mark.parametrize("threads", [1, 2])
def test_a_number_below_what_one_cpu_gives_is_refused_and_nothing_walks(
    tmp_path: Path, threads: int
) -> None:
    result, uv, walk = _pass(tmp_path, threads)

    assert result.status == "refused", result
    assert "size_walk_threads" in result.refusals[0]
    assert (uv.walks, walk.walk_cpus) == (0, []), "no walk ran"
    assert uv.prunes == []


def test_an_error_of_the_limited_walk_is_recorded_and_no_prune_runs(
    tmp_path: Path,
) -> None:
    result, uv, _walk = _pass(tmp_path, 4, RecordingWalk(OSError("walk refused")))

    assert result.status == "failed", result
    assert any("walk refused" in error for error in result.errors), result.errors
    assert (uv.walks, uv.prunes) == (0, [])


def _row(**fields: Any) -> dict[str, Any]:
    return {
        "path": "/x/uv-cache",
        "uv_binary": "uv",
        "timeout_seconds": 60,
        **fields,
    }


@pytest.mark.parametrize("value", [0, -4, 2.5])
def test_a_number_that_is_not_a_count_of_threads_is_not_a_declaration(
    value: float,
) -> None:
    with pytest.raises(ValidationError, match="size_walk_threads"):
        ModelUvCache.model_validate(_row(min_gib=20.0, size_walk_threads=value))


def test_a_free_disk_rule_takes_no_thread_number_because_it_never_sizes() -> None:
    free_disk = {
        "min_free_gib": 30,
        "target_free_gib": 50,
        "buckets": ["archive-v0"],
        "keep_days": 1,
    }
    assert ModelUvCache.model_validate(_row(free_disk=free_disk)), "control"

    with pytest.raises(ValidationError, match="free_disk rule takes no"):
        ModelUvCache.model_validate(_row(free_disk=free_disk, size_walk_threads=4))


#: ``nproc`` answers the CPUs a process may run on only without these two.
_NPROC = "env -u OMP_NUM_THREADS -u OMP_THREAD_LIMIT nproc"


def _fake_uv(tmp_path: Path, body: str) -> str:
    script = tmp_path / "uv"
    script.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


def _size(uv: str, tmp_path: Path, cpus: int, timeout_s: float = 30) -> int:
    request = ModelUvCacheSizeWalkRequest(
        uv_binary=uv, cache_dir=str(tmp_path), timeout_s=timeout_s, walk_cpus=cpus
    )
    return HandlerUvCacheSizeWalk().handle(request).bytes


def _reports_its_limits(tmp_path: Path) -> tuple[str, Path]:
    """A stand-in uv that writes the CPUs it may run on and its I/O class, then answers a size."""
    seen = tmp_path / "seen"
    uv = _fake_uv(
        tmp_path,
        f'{_NPROC} > "{seen}"; ionice -p $$ >> "{seen}"; echo "$@" >> "{seen}"; echo 12345',
    )
    return uv, seen


def test_the_limited_walk_runs_on_that_many_cpus_at_idle_io_priority(
    tmp_path: Path,
) -> None:
    uv, seen = _reports_its_limits(tmp_path)
    nproc_env = {k: v for k, v in os.environ.items() if not k.startswith("OMP_")}
    allowed = int(
        subprocess.run(
            ["nproc"], check=True, capture_output=True, text=True, env=nproc_env
        ).stdout
    )

    assert _size(uv, tmp_path, 1) == 12345
    walk = f"cache size --cache-dir {tmp_path}"
    assert seen.read_text().split("\n")[:3] == ["1", "idle", walk]

    assert ProcessUvCache().size_bytes(uv, str(tmp_path), 30) == 12345
    cpus, _io_class, argv = seen.read_text().split("\n")[:3]
    assert (int(cpus), argv) == (allowed, "cache size"), "control: no limit declared"


def test_the_limit_stays_inside_the_cpus_the_pass_itself_may_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def fake(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "4096\n", "")

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: {9, 2, 5}, raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")

    _size("uv", tmp_path, 2)
    _size("uv", tmp_path, 40)

    prefix = ["ionice", "-c3", "taskset", "-c"]
    walk = ["uv", "cache", "size", "--cache-dir", str(tmp_path)]
    assert seen == [[*prefix, "5,9", *walk], [*prefix, "2,5,9", *walk]]


def test_a_host_without_ionice_still_limits_the_cpus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def fake(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "4096\n", "")

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: {0, 1}, raising=False)
    monkeypatch.setattr(
        shutil, "which", lambda name: None if name == "ionice" else f"/usr/bin/{name}"
    )

    _size("uv", tmp_path, 1)

    walk = ["uv", "cache", "size", "--cache-dir", str(tmp_path)]
    assert seen == [["taskset", "-c", "1", *walk]]


def test_a_declared_limit_that_cannot_be_applied_runs_no_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **_kw: ran.append(argv))
    monkeypatch.setattr(
        shutil, "which", lambda name: None if name == "taskset" else f"/usr/bin/{name}"
    )

    with pytest.raises(OSError, match="taskset"):
        _size("uv", tmp_path, 1)

    assert ran == []


def test_a_limited_walk_that_outlives_its_timeout_is_killed_and_names_uv(
    tmp_path: Path,
) -> None:
    uv = _fake_uv(tmp_path, "exec sleep 30")
    with pytest.raises(NotFinishedError, match=r"uv cache size: no answer"):
        _size(uv, tmp_path, 1, timeout_s=0.5)


def test_an_error_of_a_limited_uv_is_an_error_of_the_walk(tmp_path: Path) -> None:
    uv = _fake_uv(tmp_path, "echo boom >&2; exit 2")
    with pytest.raises(OSError, match="boom"):
        _size(uv, tmp_path, 1)


def test_a_binary_that_is_missing_under_the_limit_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(OSError, match="no-such-uv"):
        _size(str(tmp_path / "no-such-uv"), tmp_path, 1)


def test_output_with_no_size_is_an_error(tmp_path: Path) -> None:
    uv = _fake_uv(tmp_path, "echo warning")
    with pytest.raises(OSError, match="no integer"):
        _size(uv, tmp_path, 1)


@pytest.mark.parametrize("cpus", [0, -1])
def test_a_walk_on_no_cpu_is_not_a_request(tmp_path: Path, cpus: int) -> None:
    with pytest.raises(ValidationError):
        _size("uv", tmp_path, cpus)


def test_a_declared_row_walks_its_own_cache_on_one_cpu_through_the_default_services(
    tmp_path: Path,
) -> None:
    """The composition the tick uses: no container is passed, so the walk is the one the node binds."""
    path = tmp_path / "uv-cache"
    path.mkdir()
    seen = tmp_path / "seen"
    uv = _fake_uv(tmp_path, f'echo "$({_NPROC}) $*" >> "{seen}"; echo 1')
    row = {**_uv_cache(path), "uv_binary": uv, "size_walk_threads": 4}

    result = HandlerHostRetention(
        now=lambda: NOW,
        references=ProcessReferences,
        ports=make_ports(uv=FakeUv(size=50 * _GIB)),
    ).handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, uv_caches=[row]),
        )
    )

    assert result.status == "ok", result
    walk = f"1 cache size --cache-dir {path}"
    assert seen.read_text().splitlines() == [walk]
