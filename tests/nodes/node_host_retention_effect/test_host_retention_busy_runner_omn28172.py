# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runner that is never idle for long is still held to its limits, in the gap between two jobs (OMN-28172).

On 2026-12-22 the pass skipped 16 of 16 runners of one pool and 12 of 12 of another because each ran a job, while each
held a 25 GiB uv cache against a 4 GiB limit.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers import (
    handler_host_retention,
    host_retention_ports,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    tree_bytes,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    DockerCiHostRemove,
    DockerCiHostState,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    CONTAINER_WORK,
    FakeRunnerRemove,
    FakeRunnerState,
    make_ports,
    run,
)
from tests.nodes.node_host_retention_effect.test_host_retention import (
    runner_fields,
    runner_scene,
)

pytestmark = pytest.mark.unit

GIB = 2**30
ASIDE = f"{CONTAINER_WORK}/_tool/.evicted"


class JobEndsAfter(FakeRunnerState):
    """Busy for the first ``reads`` looks, then in the gap between two jobs."""

    def __init__(self, reads: int) -> None:
        super().__init__(False)
        self.busy_reads = reads

    def is_idle(self, container: str) -> bool | None:
        self.reads += 1
        return self.reads > self.busy_reads


def test_runner_cache_limit_is_applied_in_the_gap_after_a_job(tmp_path: Path) -> None:
    big, mid, small = runner_scene(tmp_path)
    budget = (tree_bytes(mid) + tree_bytes(small) + 1) / GIB
    remover = FakeRunnerRemove(big.parent)

    result = run(
        tmp_path,
        runner_fields(tmp_path, budget),
        ports=make_ports(runner_state=JobEndsAfter(5), runner_remove=remover),
    )

    # One rename while no job runs, into a folder the before-job hook keeps; the removal follows.
    assert remover.requests == [("ci-runner-1", CONTAINER_WORK, ("big",), ASIDE)]
    assert remover.calls == [("ci-runner-1", ASIDE)]
    assert not big.exists()
    assert mid.exists()
    assert small.exists()
    assert result.totals[0].freed_bytes > 0
    assert [Path(item.path).name for item in result.items] == ["big"]


def test_runner_cache_limit_sets_every_runner_aside_before_it_removes_any(
    tmp_path: Path,
) -> None:
    """A removal takes minutes, and inside the watch it hid the other runners' gaps."""
    order: list[str] = []

    class Recorder(FakeRunnerRemove):
        def set_aside(self, container: str, *_: Any) -> None:
            order.append(f"aside {container}")

        def remove(self, container: str, *_: Any) -> None:
            order.append(f"remove {container}")

    runner_scene(tmp_path)
    shutil.copytree(tmp_path / "runners" / "1", tmp_path / "runners" / "2")
    fields = runner_fields(tmp_path, 0)
    fields["runner_groups"][0]["ids"] = ["1", "2"]
    run(
        tmp_path,
        fields,
        ports=make_ports(runner_state=JobEndsAfter(2), runner_remove=Recorder()),
    )

    assert order == [
        "aside ci-runner-1",
        "aside ci-runner-2",
        "remove ci-runner-1",
        "remove ci-runner-2",
    ]


def test_sizing_stops_once_an_entry_is_past_the_limit(tmp_path: Path) -> None:
    for name in range(50):
        (tmp_path / f"f{name}").write_text("x" * 5000)
    whole = tree_bytes(tmp_path)

    read = handler_host_retention._bytes_up_to(tmp_path, 10_000, 60)

    assert 10_000 < read < whole / 2
    assert handler_host_retention._bytes_up_to(tmp_path, whole, 60) == whole


def test_an_entry_not_sized_in_time_counts_as_over_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "small").write_text("x")
    ticks = iter(range(0, 1000, 40))
    monkeypatch.setattr(handler_host_retention, "_monotonic", lambda: next(ticks))

    assert handler_host_retention._bytes_up_to(tmp_path, GIB, 60) == GIB + 1


def test_runner_cache_limit_touches_nothing_while_the_job_runs(
    tmp_path: Path, gap_clock: list[float]
) -> None:
    big, _mid, _small = runner_scene(tmp_path)
    remover = FakeRunnerRemove(big.parent)

    result = run(
        tmp_path,
        runner_fields(tmp_path, 0),
        ports=make_ports(runner_state=FakeRunnerState(False), runner_remove=remover),
    )

    assert big.exists()
    assert (remover.requests, remover.calls) == ([], [])
    assert [k.reason for k in result.kept] == ["runner_busy"]
    assert 899 <= gap_clock[0] <= 901  # the wait is bounded


def test_runner_cache_limit_does_not_wait_for_a_runner_under_its_limit(
    tmp_path: Path, gap_clock: list[float]
) -> None:
    big, _mid, _small = runner_scene(tmp_path)

    run(
        tmp_path,
        runner_fields(tmp_path, 1),
        ports=make_ports(
            runner_state=FakeRunnerState(False),
            runner_remove=FakeRunnerRemove(big.parent),
        ),
    )

    assert gap_clock[0] == 0


def test_runner_cache_limit_dry_run_lists_the_excess_and_does_not_wait(
    tmp_path: Path, gap_clock: list[float]
) -> None:
    big, _mid, _small = runner_scene(tmp_path)
    remover = FakeRunnerRemove(big.parent)

    result = run(
        tmp_path,
        runner_fields(tmp_path, 0),
        ports=make_ports(runner_state=JobEndsAfter(1), runner_remove=remover),
        dry_run=True,
    )

    assert {Path(item.path).name for item in result.items} == {"big", "mid", "small"}
    assert (remover.requests, gap_clock[0]) == ([], 0)
    assert big.exists()


def test_runner_cache_limit_takes_the_pre_commit_index_with_a_folder_it_names(
    tmp_path: Path,
) -> None:
    big, mid, small = runner_scene(tmp_path)
    (big.parent / "db.db").write_text("index")
    budget = (tree_bytes(mid) + tree_bytes(small) + 100) / GIB
    remover = FakeRunnerRemove(big.parent)

    run(
        tmp_path,
        runner_fields(tmp_path, budget),
        ports=make_ports(runner_state=JobEndsAfter(1), runner_remove=remover),
    )

    assert remover.requests[0][2][-1] == "db.db"
    assert not (big.parent / "db.db").exists()


def test_what_an_earlier_pass_left_set_aside_goes_while_a_job_runs(
    tmp_path: Path,
) -> None:
    big, _mid, _small = runner_scene(tmp_path)
    left = big.parent / "_tool" / ".evicted"
    left.mkdir(parents=True)
    remover = FakeRunnerRemove(big.parent / "_tool")

    run(
        tmp_path,
        runner_fields(tmp_path, 1),
        ports=make_ports(runner_state=FakeRunnerState(False), runner_remove=remover),
    )

    assert remover.calls == [("ci-runner-1", ASIDE)]
    assert not left.exists()
    assert big.exists()


def _run_locally(home: Path, seen: list[list[str]]) -> Any:
    def run_inside(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.run(
            argv[argv.index("sh") :],
            env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=False,
        )

    return run_inside


def test_set_aside_renames_each_name_as_the_runner_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "actions-runner" / "_work"
    for name in (".uv-cache", "-c", "$(id)", "stays"):
        (root / name).mkdir(parents=True)
    seen: list[list[str]] = []
    monkeypatch.setattr(host_retention_ports, "_run", _run_locally(tmp_path, seen))

    DockerCiHostRemove(5).set_aside(
        "ci-runner-1",
        "runner",
        CONTAINER_WORK,
        [".uv-cache", "-c", "$(id)", "gone"],
        ASIDE,
    )

    assert sorted(p.name for p in root.iterdir()) == ["_tool", "stays"]
    moved = {p.name for p in (root / "_tool" / ".evicted").glob("*/*")}
    assert moved | {".uv-cache"} == {".uv-cache", "-c", "$(id)"}
    assert seen[0][:5] == ["docker", "exec", "--user", "runner", "ci-runner-1"]


@pytest.mark.parametrize("name", ["", ".", "..", "a/b"])
def test_a_name_that_is_not_a_direct_entry_is_refused(name: str) -> None:
    with pytest.raises(OSError, match="direct entry"):
        DockerCiHostRemove(5).set_aside("c", "runner", "tmp", [name], "tmp/.evicted")


@pytest.mark.parametrize("path", ["", "/etc", "tmp/../..", "a//b"])
def test_a_folder_outside_the_home_is_refused(path: str) -> None:
    with pytest.raises(OSError, match="relative to the home"):
        DockerCiHostRemove(5).set_aside("c", "runner", path, ["x"], "tmp/.evicted")


@pytest.mark.parametrize(
    ("top", "code", "between"),
    [
        ("PID ELAPSED COMMAND\n10 900 Runner.Listener run\n", 0, True),
        (
            "PID ELAPSED COMMAND\n10 900 Runner.Listener run\n11 1 Runner.Worker x\n",
            0,
            True,
        ),
        (
            "PID ELAPSED COMMAND\n10 900 Runner.Listener run\n11 2 Runner.Worker x\n",
            0,
            False,
        ),
        ("PID ELAPSED COMMAND\n11 ? Runner.Worker x\n", 0, False),
        ("", 0, False),
        ("", 1, False),
    ],
)
def test_a_job_past_its_set_up_or_an_unread_runner_is_not_the_gap(
    monkeypatch: pytest.MonkeyPatch, top: str, code: int, between: bool
) -> None:
    monkeypatch.setattr(
        host_retention_ports,
        "_run",
        lambda argv, **_: subprocess.CompletedProcess(argv, code, top, ""),
    )
    assert DockerCiHostState(5).between_jobs("ci-runner-1", 1) is between
