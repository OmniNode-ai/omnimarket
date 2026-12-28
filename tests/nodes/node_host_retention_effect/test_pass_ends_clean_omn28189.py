# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cache retention pass ends 0 for three readings of 2026-12-22 and still fails on a real failure (OMN-28189).

A CI env folder is sealed read-only (``chmod -R a-w``), so ``rm`` of one set aside was refused; one uv bucket scan
outran its share of the class budget; and a lane run folder lost files while the pass removed or archived it.
"""

from __future__ import annotations

import errno
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers import host_retention_ports
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    DockerCiHostRemove,
    FilesystemUvArchive,
    RemovalDeniedError,
    ScanDeadlineError,
    ScanIncompleteError,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelUvArchiveEntry,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick import (
    run_once,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    DAY,
    NOW,
    FakeArchive,
    FakeClosure,
    FakeRunnerRemove,
    FakeRunnerState,
    FakeUv,
    FakeUvArchive,
    entry,
    make_ports,
    overlay_file,
    results_class,
)
from tests.nodes.node_host_retention_effect.test_host_retention import (
    runner_fields,
    runner_scene,
)
from tests.nodes.node_host_retention_effect.test_host_retention_uv_cap import (
    _GIB,
    _uv_cache,
)

pytestmark = pytest.mark.unit


def _pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, Any],
    ports: Any,
    class_name: str,
) -> tuple[int, dict[str, Any]]:
    monkeypatch.setenv("ONEX_HOST_RETENTION_OVERLAY", overlay_file(tmp_path, **fields))
    handler = HandlerHostRetention(
        now=lambda: NOW, references=lambda: ProcessReferences(), ports=ports
    )
    return run_once(
        host_name="pool-a", dry_run=False, classes=(class_name,), handler=handler
    )


# ------------------------------------------------------- a set-aside entry rm is refused


def _shell(home: Path, path_dirs: str = "") -> Any:
    """Run the script the adapter would ``docker exec``, here, with ``home`` as the runner's home."""

    def run_inside(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv[argv.index("sh") :],
            env={"HOME": str(home), "PATH": f"{path_dirs}/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=False,
        )

    return run_inside


def _sealed(root: Path) -> Path:
    env = root / "aside" / "tmpdir" / "repo" / "digest"
    env.mkdir(parents=True)
    (env / "manifest.json").write_text("{}")
    for folder in (env, env.parent):
        folder.chmod(0o555)
    return root / "aside"


@pytest.mark.skipif(
    os.getuid() == 0, reason="root is not refused by a read-only folder"
)
def test_a_sealed_env_set_aside_is_removed_by_the_runner_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    aside = _sealed(home / "cache")
    monkeypatch.setattr(host_retention_ports, "_run", _shell(home))

    DockerCiHostRemove(5).remove("ci-runner-1", "runner", "cache/aside")

    assert not aside.exists()


def _stubs(tmp_path: Path, rm_stderr: str) -> str:
    """An ``rm`` that is refused and an ``id`` that names another user, so the files here count as foreign."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("rm", f'echo "{rm_stderr}" >&2\nexit 1\n'),
        ("id", "echo 4242\n"),
    ):
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}")
        (bin_dir / name).chmod(0o755)
    return f"{bin_dir}:"


@pytest.mark.parametrize(
    ("stderr", "denied"),
    [
        ("rm: cannot remove '/h/x/manifest.json': Permission denied", True),
        ("rm: cannot remove '/h/x/manifest.json': Input/output error", False),
    ],
)
def test_only_a_denial_over_another_users_files_is_typed_as_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: str, denied: bool
) -> None:
    home = tmp_path / "home"
    (home / "cache" / "aside").mkdir(parents=True)
    (home / "cache" / "aside" / "manifest.json").write_text("{}")
    monkeypatch.setattr(
        host_retention_ports, "_run", _shell(home, _stubs(tmp_path, stderr))
    )

    with pytest.raises(OSError, match=r".") as raised:
        DockerCiHostRemove(5).remove("ci-runner-1", "runner", "cache/aside")

    assert isinstance(raised.value, RemovalDeniedError) is denied


class _Refusing(FakeRunnerRemove):
    def __init__(self, error: OSError) -> None:
        super().__init__()
        self.error = error

    def remove(self, *_: Any, **__: Any) -> None:
        raise self.error


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (RemovalDeniedError(("/w/x/manifest.json",)), 0),
        (OSError("rm: Input/output error"), 3),
    ],
)
def test_a_set_aside_entry_of_another_user_is_named_and_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError, code: int
) -> None:
    big, _, _ = runner_scene(tmp_path)
    (big.parent / "_tool" / ".evicted").mkdir(parents=True)
    ports = make_ports(
        runner_state=FakeRunnerState(False), runner_remove=_Refusing(error)
    )

    got, line = _pass(
        tmp_path,
        monkeypatch,
        runner_fields(tmp_path, 1000.0),
        ports,
        "runner_work",
    )

    assert got == code, line
    if code == 0:
        assert line["per_class"][0]["kept_by_reason"]["not_removable"] == 1
        assert line["left"] == ["/w/x/manifest.json"]


# ------------------------------------------------------- a scan longer than its budget


class _SlowArchive(FakeUvArchive):
    """Yields its entries and then runs out of time."""

    def walk(self, bucket_dir: str, *args: Any) -> Iterator[ModelUvArchiveEntry]:
        yield from self.entries["archive-v0"]
        raise ScanDeadlineError(
            errno.ETIMEDOUT, "scan past the deadline", bucket_dir, entries=[]
        )


def _old(name: str) -> ModelUvArchiveEntry:
    return ModelUvArchiveEntry(
        name=name, bytes=10 * _GIB, newest_mtime=NOW - 30 * DAY, linked=False
    )


@pytest.mark.parametrize(("entries", "code"), [([_old("old-a")], 0), ([], 3)])
def test_a_scan_past_its_budget_fails_the_pass_only_when_it_removed_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entries: list[ModelUvArchiveEntry],
    code: int,
) -> None:
    path = tmp_path / "uv-cache"
    path.mkdir()
    ports = make_ports(
        uv=FakeUv(size=90 * _GIB, after=90 * _GIB),
        uv_archive=_SlowArchive(entries=entries),
    )

    got, line = _pass(
        tmp_path,
        monkeypatch,
        {"uv_caches": [_uv_cache(path, cap_gib=30.0)]},
        ports,
        "uv_cache",
    )

    assert got == code, line
    if code == 0:
        assert line["per_class"][0]["kept_by_reason"]["scan_budget_spent"] == 1


def test_the_real_walk_names_a_spent_budget_apart_from_an_unreadable_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bad").mkdir()
    with pytest.raises(ScanDeadlineError):
        list(FilesystemUvArchive().walk(str(tmp_path), 1, -1.0))

    real_lstat = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if str(path).endswith("/bad"):
            raise PermissionError(errno.EACCES, "denied", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    with pytest.raises(ScanIncompleteError) as other:
        list(FilesystemUvArchive().walk(str(tmp_path), 1, 30.0))
    assert not isinstance(other.value, ScanDeadlineError)


# ------------------------------------------- a run folder that loses files under the pass


def _lane_scene(tmp_path: Path, *, archive: bool) -> tuple[Path, dict[str, Any]]:
    root = tmp_path / "remote-lanes"
    root.mkdir(parents=True)
    old = entry(root, "lane-omega", days=10, files=2)
    fields = {
        "age_classes": [
            results_class(
                root,
                keep_days=7,
                archive=archive,
                lane_pattern="lane-(?P<lane>[a-z]+)",
            )
        ]
    }
    return old, fields


def _lane_ports(tmp_path: Path, archive: Any = None) -> Any:
    return make_ports(
        closure=FakeClosure({"omega": NOW - 10 * DAY}),
        archive=archive or FakeArchive(tmp_path / "archive"),
    )


def test_a_file_that_vanishes_while_a_run_folder_is_removed_is_no_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, fields = _lane_scene(tmp_path, archive=False)
    real_unlink = os.unlink
    lost: list[str] = []

    def unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        if not lost and str(path).endswith("f0"):
            lost.append(str(path))
            real_unlink(path, *args, **kwargs)
            raise FileNotFoundError(errno.ENOENT, "gone", str(path))
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)

    got, line = _pass(
        tmp_path, monkeypatch, fields, _lane_ports(tmp_path), "lane_results"
    )

    assert lost, "control: the file did vanish"
    assert got == 0, line
    assert not old.exists()


class _Losing(FakeArchive):
    """A file of the source vanishes while it is archived, or the archive itself is denied."""

    def __init__(self, root: Path, error: int) -> None:
        super().__init__(root)
        self.error = error

    def archive(self, source: Path, dest: Path) -> int:
        (source / "f0").unlink()
        raise OSError(self.error, "lost", str(source / "f0"))


@pytest.mark.parametrize(("error", "code"), [(errno.ENOENT, 0), (errno.EACCES, 3)])
def test_a_file_that_vanishes_while_a_run_folder_is_archived_keeps_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: int,
    code: int,
) -> None:
    old, fields = _lane_scene(tmp_path, archive=True)
    ports = _lane_ports(tmp_path, _Losing(tmp_path / "archive", error))

    got, line = _pass(tmp_path, monkeypatch, fields, ports, "lane_results")

    assert got == code, line
    assert old.exists()
    if code == 0:
        assert line["per_class"][0]["kept_by_reason"] == {"changed_under_pass": 1}


def test_a_run_folder_holding_a_dangling_link_is_no_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, fields = _lane_scene(tmp_path, archive=True)
    (old / "dangling").symlink_to(tmp_path / "nowhere")
    stamp = (NOW - 10 * DAY, NOW - 10 * DAY)
    os.utime(old / "dangling", stamp, follow_symlinks=False)
    os.utime(old, stamp)

    got, line = _pass(
        tmp_path, monkeypatch, fields, _lane_ports(tmp_path), "lane_results"
    )

    assert got == 0, line


def test_control_a_denied_removal_of_a_run_folder_still_fails_the_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, fields = _lane_scene(tmp_path, archive=False)

    def refuse(*_: Any, **__: Any) -> None:
        raise PermissionError(errno.EACCES, "denied", "f0")

    monkeypatch.setattr(shutil, "rmtree", refuse)

    got, line = _pass(
        tmp_path, monkeypatch, fields, _lane_ports(tmp_path), "lane_results"
    )

    assert got == 3, line
