# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runner may evict only from the folder whose entries the host measured."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_retention_effect import (
    runtime_host_retention_tick as tick,
)
from omnimarket.nodes.node_host_retention_effect.handlers import host_retention_ports
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    DockerCiHostRemove,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    NOW,
    FakeRunnerState,
    FakeUv,
    make_ports,
    overlay_file,
    run,
)
from tests.nodes.node_host_retention_effect.test_host_retention import (
    runner_fields,
    uv_fields,
)
from tests.nodes.node_host_retention_effect.test_host_retention_busy_runner_omn28172 import (
    JobEndsAfter,
    _run_locally,
)

pytestmark = pytest.mark.unit

_CACHE = ".cache/pip"


def _row(tmp_path: Path, *, mounted: bool) -> dict[str, Any]:
    parent = "home" if mounted else "old"
    return runner_fields(
        tmp_path,
        0,
        host_root_template=str(tmp_path / parent / "{id}" / _CACHE),
        container_root=_CACHE,
    )


@pytest.mark.parametrize("idle", [True, False])
def test_scheduled_uv_cache_pass_keeps_distinct_runner_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, idle: bool
) -> None:
    """Use the scheduled entry point and the runner adapter's real shell in a private home."""
    home = tmp_path / "home" / "1"
    private = tmp_path / "old" / "1" / _CACHE
    shared = home / _CACHE
    names = ("http-v2", "wheels", "http", "selfcheck", ".evicted")
    for root in (private, shared):
        for name in names:
            (root / name).mkdir(parents=True)
            (root / name / "data").write_text(name)
    seen: list[list[str]] = []
    monkeypatch.setattr(host_retention_ports, "_run", _run_locally(home, seen))
    fields = _row(tmp_path, mounted=False)
    fields.update(uv_fields(tmp_path, 1))
    monkeypatch.setenv("ONEX_HOST_RETENTION_OVERLAY", overlay_file(tmp_path, **fields))
    uv = FakeUv(size=2**31)
    handler = HandlerHostRetention(
        now=lambda: NOW,
        references=ProcessReferences,
        ports=make_ports(
            runner_state=FakeRunnerState() if idle else JobEndsAfter(1),
            runner_remove=DockerCiHostRemove(5),
            uv=uv,
        ),
    )
    code, line = tick.run_once(
        host_name="pool-a",
        dry_run=False,
        classes=("runner_work", "uv_cache"),
        handler=handler,
    )

    assert code == 0, line
    assert line["errors"] == []
    assert line["left"] == [str(private)]
    classes = line["per_class"]
    assert isinstance(classes, list)
    assert classes[0]["kept_by_reason"]["host_folder_not_mounted"] == 1
    assert len(uv.prunes) == 1
    assert len(seen) == 1
    assert seen[0][:5] == ["docker", "exec", "--user", "runner", "ci-runner-1"]
    for root in (private, shared):
        for name in names:
            assert (root / name / "data").read_text() == name


@pytest.mark.parametrize("idle", [True, False])
def test_matched_folder_still_evicts_beside_a_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, idle: bool
) -> None:
    home = tmp_path / "home" / "1"
    old = tmp_path / "old" / "1" / _CACHE
    work = home / "tmp"
    for root in (home / _CACHE, old, work):
        (root / "entry").mkdir(parents=True)
    fields = _row(tmp_path, mounted=False)
    fields["runner_groups"][0]["mounts"].append(
        {
            "host_root_template": str(tmp_path / "home" / "{id}" / "tmp"),
            "container_root": "tmp",
            "disposable_patterns": ["entry"],
            "keep_gib": 0,
        }
    )
    monkeypatch.setattr(host_retention_ports, "_run", _run_locally(home, []))
    result = run(
        tmp_path,
        fields,
        ports=make_ports(
            runner_state=FakeRunnerState() if idle else JobEndsAfter(1),
            runner_remove=DockerCiHostRemove(5),
        ),
    )
    assert result.status == "ok", result.refusals
    assert not result.errors
    assert (home / _CACHE / "entry").is_dir()
    assert (old / "entry").is_dir()
    assert not (work / "entry").exists()
    assert [item.path for item in result.items] == [str(work / "entry")]


@pytest.mark.parametrize(
    ("idle", "before"),
    [
        (True, "removal"),
        (False, "rename"),
        (False, "deferred removal"),
        (False, "leftover cleanup"),
    ],
)
def test_new_mount_after_measurement_is_left_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, idle: bool, before: str
) -> None:
    home = tmp_path / "home" / "1"
    other = tmp_path / "replacement"
    for root in (home, other):
        (root / _CACHE / "wheels").mkdir(parents=True)
    if before == "leftover cleanup":
        (home / _CACHE / ".evicted" / "old").mkdir(parents=True)
    sentinel = other / _CACHE / ".evicted" / "keep"
    sentinel.mkdir(parents=True)
    seen: list[list[str]] = []
    switch_after = 2 if before == "deferred removal" else 1

    def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        # Reuse the runner name with another mount between two Docker calls.
        current = other if len(seen) >= switch_after else home
        reply: subprocess.CompletedProcess[str] = _run_locally(current, seen)(
            argv, **kwargs
        )
        return reply

    monkeypatch.setattr(host_retention_ports, "_run", runner)
    result = run(
        tmp_path,
        _row(tmp_path, mounted=True),
        ports=make_ports(
            runner_state=FakeRunnerState() if idle else JobEndsAfter(1),
            runner_remove=DockerCiHostRemove(5),
        ),
    )
    if before == "deferred removal":
        assert list((home / _CACHE / ".evicted").glob("*/wheels"))
    else:
        assert (home / _CACHE / "wheels").is_dir()
    assert (other / _CACHE / "wheels").is_dir()
    assert list(sentinel.parent.iterdir()) == [sentinel]
    assert not result.items
    assert any("runner mount changed" in error for error in result.errors)


@pytest.mark.parametrize("reply", [(0, "bad"), (0, "1:2\n3:4\n"), (1, "")])
def test_unreadable_mount_names_the_failure_and_stops_before_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: tuple[int, str]
) -> None:
    cache = tmp_path / "home" / "1" / _CACHE
    (cache / "entry").mkdir(parents=True)
    calls: list[list[str]] = []

    def unreadable(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, *reply, "read failed")

    monkeypatch.setattr(host_retention_ports, "_run", unreadable)
    monkeypatch.setenv(
        "ONEX_HOST_RETENTION_OVERLAY",
        overlay_file(tmp_path, **_row(tmp_path, mounted=True)),
    )
    code, line = tick.run_once(
        host_name="pool-a",
        dry_run=False,
        classes=("runner_work",),
        handler=HandlerHostRetention(
            references=ProcessReferences,
            ports=make_ports(runner_remove=DockerCiHostRemove(5)),
        ),
    )
    assert code == tick.EXIT_INDETERMINATE
    assert "runner mount" in str(line["errors"])
    assert str(cache) in str(line["errors"])
    assert len(calls) == 1
    assert "stat" in calls[0][7]
    assert (cache / "entry").is_dir()


def test_dry_run_does_not_propose_entries_of_a_different_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home" / "1"
    old = tmp_path / "old" / "1" / _CACHE
    (home / _CACHE).mkdir(parents=True)
    (old / "entry").mkdir(parents=True)
    monkeypatch.setattr(host_retention_ports, "_run", _run_locally(home, []))
    result = run(
        tmp_path,
        _row(tmp_path, mounted=False),
        dry_run=True,
        ports=make_ports(runner_remove=DockerCiHostRemove(5)),
    )
    assert [(k.path, k.reason) for k in result.kept] == [
        (str(old), "host_folder_not_mounted")
    ]
    assert not result.items


def test_first_runner_group_declares_only_its_own_mounted_folders() -> None:
    overlay = Path(tick.__file__).with_name("overlay.example.yaml")
    group = yaml.safe_load(overlay.read_text())["hosts"][0]["runner_groups"][0]
    # Only the drive and runner prefix vary between the example and the observed mounts.
    assert group["ids"] == [str(i) for i in range(1, 13)]
    assert len(group["mounts"]) == 2
    for runner in group["ids"]:
        prefix = (
            group["container_template"].format(id=runner).removesuffix(f"-{runner}")
        )
        assert {
            row["container_root"]: Path(
                row["host_root_template"].format(id=runner)
            ).parts[-4:]
            for row in group["mounts"]
        } == {
            "actions-runner/_work": ("runners", prefix, runner, "work"),
            "tmp": ("runners", prefix, runner, "tmp"),
        }
