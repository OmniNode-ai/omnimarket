# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Temp-directory retention, built from the recorded facts of two lab hosts.

Recorded on 2026-11-05: the RAM filesystem upkeep of both hosts skips every dot-prefixed entry of the
runs mount, so ``.tmp`` (the lanes' TMPDIR) held entries from three days back that no lane held, and
``.pnpm-store`` had no ceiling; the root disk of the larger host held tens of thousands of /tmp
entries that no rule named. Every host, path and number below is fixture data.
"""

from __future__ import annotations

import os
import socket
import stat
import subprocess
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest

from omnimarket.nodes.node_temp_retention_effect import runtime_temp_retention
from omnimarket.nodes.node_temp_retention_effect.handlers import handler_temp_retention
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    NODE_DIR,
    ProcessReferences,
    RefusalError,
    host_row,
    load_bounds,
    load_overlay,
    load_schedule,
    read_process_references,
    run_pass,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention import (
    ModelRetentionBounds,
    ModelRetentionPass,
    ModelRetentionWindows,
    ModelStoreCeiling,
    ModelTempRetentionHost,
    ModelTempRetentionOverlay,
    ModelTempRoot,
)

pytestmark = pytest.mark.unit

HOUR = 3600.0
NOW = 2_000_000_000.0
WINDOWS = ModelRetentionWindows(
    retain_hours=12, pressure_percent=80, pressure_retain_hours=2
)
UID = os.getuid()


def bounds() -> ModelRetentionBounds:
    return load_bounds()


def age(path: Path, hours: float) -> None:
    """Set the modification time of a path and, for a directory, everything under it, ``hours`` ago."""
    stamp = NOW - hours * HOUR
    for current, dirs, files in os.walk(path, topdown=False, followlinks=False):
        for name in [*dirs, *files]:
            os.utime(os.path.join(current, name), (stamp, stamp), follow_symlinks=False)
    os.utime(path, (stamp, stamp), follow_symlinks=False)


def host(
    tmp_path: Path,
    *,
    temp_root: Path | None = None,
    patterns: tuple[str, ...] = (),
    ceiling_mib: int = 1,
) -> ModelTempRetentionHost:
    return ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=WINDOWS,
        temp_roots=(
            ModelTempRoot(
                path=str(temp_root or tmp_path / "runs" / ".tmp"),
                protected_name_patterns=patterns,
            ),
        ),
        store_ceilings=(
            ModelStoreCeiling(
                path=str(tmp_path / "runs" / ".pnpm-store"),
                kind="pnpm",
                ceiling_mib=ceiling_mib,
            ),
        ),
    )


def make_tmp(tmp_path: Path) -> Path:
    root = tmp_path / "runs" / ".tmp"
    root.mkdir(parents=True)
    return root


def nothing_held() -> ProcessReferences:
    return ProcessReferences(directories=[], blobs=[])


def used(percent: float) -> Callable[[Path], float]:
    return lambda _path: percent


def go(
    h: ModelTempRetentionHost,
    *,
    percent: float = 10.0,
    refs: Callable[[], ProcessReferences | None] = nothing_held,
    dry_run: bool = False,
    uid: int = UID,
) -> ModelRetentionPass:
    return run_pass(
        h,
        bounds(),
        now=NOW,
        uid=uid,
        dry_run=dry_run,
        references=refs,
        used_percent=used(percent),
    )


def test_old_unheld_entry_directly_under_tmp_is_removed(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    old = root / "contract-validation-step-0jvbj2bw"
    (old / "nested").mkdir(parents=True)
    (old / "nested" / "file.txt").write_text("x" * 4096)
    age(old, 72)
    report = go(host(tmp_path))
    assert not old.exists()
    assert report.removed == (str(old),)
    assert report.removed_count == 1
    assert report.freed_mib >= 0


@pytest.mark.parametrize(
    ("budget_seconds", "removed_count"),
    [(2.0, 2), (None, 5)],
    ids=["budget", "no-budget"],
)
def test_pass_budget_stops_between_entries(
    tmp_path: Path, budget_seconds: float | None, removed_count: int
) -> None:
    root = make_tmp(tmp_path)
    entries = [root / f"old-{index}" for index in range(5)]
    for entry in entries:
        entry.mkdir()
        age(entry, 72)

    def clock() -> float:
        assert budget_seconds is not None
        return float(sum(not entry.exists() for entry in entries))

    report = run_pass(
        host(tmp_path),
        bounds(),
        now=NOW,
        uid=UID,
        references=nothing_held,
        used_percent=used(10.0),
        budget_seconds=budget_seconds,
        clock=clock,
    )

    assert sorted(root.iterdir()) == entries[removed_count:]
    assert report.removed_count == removed_count
    assert report.deferred_count == 5 - removed_count
    assert report.budget_exhausted is (budget_seconds is not None)
    assert not report.errors


@pytest.mark.parametrize("first_root_pending", [0, 1])
def test_exhausted_budget_skips_later_roots_and_stores(
    tmp_path: Path, first_root_pending: int
) -> None:
    root = make_tmp(tmp_path)
    first = root / "first"
    first.mkdir()
    age(first, 72)
    if first_root_pending:
        pending = root / "pending"
        pending.mkdir()
        age(pending, 72)
    later = root.with_name("tmp") / "old"
    later.mkdir(parents=True)
    age(later, 72)
    store = root.with_name(".pnpm-store")
    fill_store(store, 3)
    h = host(tmp_path)
    h = h.model_copy(
        update={"temp_roots": (*h.temp_roots, ModelTempRoot(path=str(later.parent)))}
    )

    def first_root_usage(path: Path) -> float:
        assert path == root
        return 85.0

    report = run_pass(
        h,
        bounds(),
        now=NOW,
        uid=UID,
        references=nothing_held,
        used_percent=first_root_usage,
        budget_seconds=1.0,
        clock=lambda: float(not first.exists()),
    )

    assert report.removed == (str(first),)
    assert later.is_dir()
    assert (store / "v11").is_dir()
    assert report.deferred_count == first_root_pending + 1
    assert report.budget_exhausted
    assert report.stores == (f"{store}: skipped, the pass budget ended",)
    assert not report.errors


@pytest.mark.parametrize(
    ("budget_override", "removed_count"),
    [(None, 1), ("0", 2), ("1.5", 0)],
    ids=["default", "disabled", "overridden"],
)
def test_run_applies_the_pass_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    budget_override: str | None,
    removed_count: int,
) -> None:
    root = make_tmp(tmp_path)
    for name in ("first", "second"):
        entry = root / name
        entry.mkdir()
        age(entry, 72)
    h = host(tmp_path).model_copy(update={"store_ceilings": ()})
    overlay = tmp_path / "overlay.json"
    overlay.write_text(ModelTempRetentionOverlay(hosts=(h,)).model_dump_json())
    default_budget = 0.8 * load_schedule().cadence.timeout_start_seconds
    clock = iter((0.0, default_budget - 0.01, default_budget)).__next__
    monkeypatch.setattr(
        handler_temp_retention, "run_pass", partial(run_pass, clock=clock)
    )
    monkeypatch.setattr(
        runtime_temp_retention,
        "HandlerTempRetention",
        partial(
            handler_temp_retention.HandlerTempRetention,
            now=lambda: NOW,
            references=nothing_held,
        ),
    )

    argv = ["run", "--host", h.name, "--overlay", str(overlay), "--dry-run"]
    if budget_override is not None:
        argv.extend(["--budget-seconds", budget_override])
    assert runtime_temp_retention.main(argv) == 0
    report = ModelRetentionPass.model_validate_json(capsys.readouterr().out)
    assert report.removed_count == removed_count
    assert report.deferred_count == 2 - removed_count
    assert report.budget_exhausted is (removed_count < 2)
    assert not report.errors


def test_old_unheld_run_under_a_pytest_root_is_removed(tmp_path: Path) -> None:
    root = tmp_path / "pytest-of-someone"
    old = root / "pytest-3"
    new = root / "pytest-4"
    old.mkdir(parents=True)
    new.mkdir()
    age(old, 20)
    age(new, 1)

    report = go(host(tmp_path, temp_root=root))

    assert not old.exists()
    assert new.is_dir()
    assert report.removed == (str(old),)
    assert report.windows[str(root)] == 12.0


@pytest.mark.parametrize("leaf_name", ["pytest-of-", "pytest-off-someone"])
def test_a_root_with_an_invalid_pytest_leaf_name_is_refused(
    tmp_path: Path, leaf_name: str
) -> None:
    root = tmp_path / leaf_name
    root.mkdir()

    with pytest.raises(RefusalError) as exc_info:
        go(host(tmp_path, temp_root=root))

    assert "leaf names ('tmp', '.tmp')" in str(exc_info.value)
    assert "leaf patterns ('pytest-of-?*',)" in str(exc_info.value)


def test_the_contract_loads_the_pytest_root_leaf_pattern() -> None:
    assert load_bounds().temp_root_leaf_patterns == ("pytest-of-?*",)


def test_old_unheld_entry_with_a_read_only_directory_inside_is_removed(
    tmp_path: Path,
) -> None:
    """Recorded on 2026-11-07 on the larger host: the pass reported
    ``/tmp/pytest-of-<user>: PermissionError`` in ``errors`` every 5 minutes and the timer unit
    failed, because the old entry held a directory with its write bit cleared (a test's read-only
    fixture), so the files inside it could not be unlinked and the entry never left."""
    root = make_tmp(tmp_path)
    old = root / "pytest-of-pool"
    locked = old / "pytest-3" / "test_read_only0"
    locked.mkdir(parents=True)
    (locked / "file.txt").write_text("x" * 4096)
    age(old, 72)
    locked.chmod(0o555)
    (old / "pytest-3").chmod(0o555)
    try:
        report = go(host(tmp_path))
    finally:
        if old.exists():
            for current, dirs, _files in os.walk(old):
                for name in dirs:
                    os.chmod(os.path.join(current, name), 0o700)
    assert report.errors == ()
    assert not old.exists()
    assert report.removed == (str(old),)
    assert report.removed_count == 1


def test_old_unheld_file_and_symlink_are_removed_without_following_the_target(
    tmp_path: Path,
) -> None:
    root = make_tmp(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    json_file = root / "chain-gen-node_delegation_orchestrator-1.json"
    json_file.write_text("{}")
    link = root / "link-to-outside"
    link.symlink_to(outside)
    age(json_file, 72)
    age(link, 72)
    go(host(tmp_path))
    assert not json_file.exists()
    assert not link.is_symlink()
    assert (outside / "keep.txt").read_text() == "keep"


def test_entry_held_by_a_live_process_directory_survives(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    held = root / "held"
    (held / "deep").mkdir(parents=True)
    age(held, 72)
    report = go(
        host(tmp_path),
        refs=lambda: ProcessReferences(directories=[held / "deep"], blobs=[]),
    )
    assert held.exists()
    assert report.busy == (str(held),)
    assert report.busy_count == 1


def test_entry_named_by_a_live_process_command_or_environment_survives(
    tmp_path: Path,
) -> None:
    root = make_tmp(tmp_path)
    named = root / "named"
    named.mkdir()
    age(named, 72)
    go(
        host(tmp_path),
        refs=lambda: ProcessReferences(directories=[], blobs=[f"X={named}/out.log"]),
    )
    assert named.exists()


def test_entry_inside_the_window_survives_and_the_window_is_shorter_under_pressure(
    tmp_path: Path,
) -> None:
    root = make_tmp(tmp_path)
    five_hours = root / "five-hours"
    five_hours.mkdir()
    age(five_hours, 5)
    calm = go(host(tmp_path), percent=50.0)
    assert five_hours.exists()
    assert calm.windows[str(root)] == 12.0
    pressed = go(host(tmp_path), percent=85.0)
    assert not five_hours.exists()
    assert pressed.windows[str(root)] == 2.0


def test_recent_nested_content_keeps_the_whole_entry(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    busy_tree = root / "busy-tree"
    (busy_tree / "a" / "b").mkdir(parents=True)
    (busy_tree / "a" / "b" / "fresh.log").write_text("now")
    age(busy_tree, 72)
    stamp = NOW - 600
    os.utime(busy_tree / "a" / "b" / "fresh.log", (stamp, stamp))
    go(host(tmp_path))
    assert (busy_tree / "a" / "b" / "fresh.log").exists()


def test_entry_of_another_user_is_kept(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    theirs = root / "theirs"
    theirs.mkdir()
    age(theirs, 72)
    report = go(host(tmp_path), uid=UID + 1)
    assert theirs.exists()
    assert report.kept_count == 1


def test_protected_name_is_kept_and_everything_else_is_not(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    session = root / "claude-1000"
    session.mkdir()
    other = root / "claude-other"
    other.mkdir()
    age(session, 72)
    age(other, 72)
    go(host(tmp_path, patterns=(r"claude-[0-9]+",)))
    assert session.exists()
    assert not other.exists()


def test_entry_holding_a_socket_is_kept(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    daemon = root / "daemon-dir"
    daemon.mkdir()
    # a unix socket path is limited to about 100 bytes, so bind it under a short relative name
    previous = os.getcwd()
    os.chdir(daemon)
    try:
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind("s")
    finally:
        os.chdir(previous)
    assert stat.S_ISSOCK((daemon / "s").lstat().st_mode)
    age(daemon, 72)
    try:
        go(host(tmp_path))
    finally:
        listener.close()
    assert daemon.exists()


def test_dry_run_removes_nothing_and_reports_the_entry(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    old = root / "old"
    old.mkdir()
    age(old, 72)
    report = go(host(tmp_path), dry_run=True)
    assert old.exists()
    assert report.removed == (str(old),)
    assert report.dry_run is True


def test_without_a_process_read_nothing_is_removed(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    old = root / "old"
    old.mkdir()
    age(old, 72)
    report = go(host(tmp_path), refs=lambda: None)
    assert old.exists()
    assert report.errors
    assert "process" in report.errors[0]


def test_a_root_whose_leaf_name_the_contract_does_not_allow_is_refused(
    tmp_path: Path,
) -> None:
    unsafe = tmp_path / "home"
    unsafe.mkdir()
    h = ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=WINDOWS,
        temp_roots=(ModelTempRoot(path=str(unsafe)),),
    )
    with pytest.raises(RefusalError):
        go(h)


def test_a_symlinked_root_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "runs").mkdir()
    (tmp_path / "runs" / ".tmp").symlink_to(real)
    with pytest.raises(RefusalError):
        go(host(tmp_path))


def test_a_missing_root_is_reported_not_created(tmp_path: Path) -> None:
    report = go(host(tmp_path))
    assert not (tmp_path / "runs").exists()
    assert report.refused
    assert "not a directory" in report.refused[0]


def run_cli_with_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    result: ModelRetentionPass,
) -> int:
    """Run the ``run`` verb with the handler answering ``result``; return its exit status."""

    class FixedHandler:
        def handle(self, request: object) -> ModelRetentionPass:
            return result

    monkeypatch.setattr(runtime_temp_retention, "HandlerTempRetention", FixedHandler)
    overlay = tmp_path / "overlay.json"
    overlay.write_text(
        ModelTempRetentionOverlay(hosts=(host(tmp_path),)).model_dump_json()
    )
    code = runtime_temp_retention.main(
        ["run", "--host", "pool-a", "--overlay", str(overlay), "--budget-seconds", "0"]
    )
    assert ModelRetentionPass.model_validate_json(capsys.readouterr().out) == result
    return code


def test_a_refused_only_result_exits_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = ModelRetentionPass(
        host="pool-a",
        dry_run=False,
        refused=("/tmp/pytest-of-jonah: not a directory, so nothing was read",),
    )
    assert run_cli_with_result(tmp_path, monkeypatch, capsys, result) == 0


def test_a_result_with_an_error_still_exits_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = ModelRetentionPass(
        host="pool-a",
        dry_run=False,
        refused=("/tmp/pytest-of-jonah: not a directory, so nothing was read",),
        errors=("/tmp/x/entry: PermissionError",),
    )
    assert run_cli_with_result(tmp_path, monkeypatch, capsys, result) == 1


def test_a_missing_root_run_exits_zero_and_reports_the_skip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    overlay = tmp_path / "overlay.json"
    overlay.write_text(
        ModelTempRetentionOverlay(hosts=(host(tmp_path),)).model_dump_json()
    )
    monkeypatch.setattr(
        runtime_temp_retention,
        "HandlerTempRetention",
        partial(
            handler_temp_retention.HandlerTempRetention,
            now=lambda: NOW,
            references=nothing_held,
        ),
    )
    code = runtime_temp_retention.main(
        ["run", "--host", "pool-a", "--overlay", str(overlay), "--budget-seconds", "0"]
    )
    report = ModelRetentionPass.model_validate_json(capsys.readouterr().out)
    assert code == 0
    assert "not a directory" in report.refused[0]
    assert not report.errors


def fill_store(store: Path, mib: int) -> None:
    version = store / "v11"
    (version / "files" / "ab").mkdir(parents=True)
    with (version / "files" / "ab" / "blob").open("wb") as handle:
        handle.write(b"\0" * mib * 1024 * 1024)
    (version / "index.db").write_bytes(b"sqlite")


def test_pnpm_store_over_its_ceiling_is_emptied_under_pressure(tmp_path: Path) -> None:
    make_tmp(tmp_path)
    store = tmp_path / "runs" / ".pnpm-store"
    fill_store(store, 3)
    report = go(host(tmp_path, ceiling_mib=1), percent=85.0)
    assert not (store / "v11").exists()
    assert store.is_dir()
    assert any("removed" in line for line in report.stores)
    assert report.freed_mib >= 3


def test_pnpm_store_is_kept_below_the_pressure_mark_and_below_its_ceiling(
    tmp_path: Path,
) -> None:
    make_tmp(tmp_path)
    store = tmp_path / "runs" / ".pnpm-store"
    fill_store(store, 3)
    go(host(tmp_path, ceiling_mib=1), percent=50.0)
    assert (store / "v11").exists()
    go(host(tmp_path, ceiling_mib=64), percent=85.0)
    assert (store / "v11").exists()


def test_pnpm_store_a_live_process_names_is_kept(tmp_path: Path) -> None:
    make_tmp(tmp_path)
    store = tmp_path / "runs" / ".pnpm-store"
    fill_store(store, 3)
    report = go(
        host(tmp_path, ceiling_mib=1),
        percent=85.0,
        refs=lambda: ProcessReferences(
            directories=[], blobs=[f"PNPM_HOME={store}/v11"]
        ),
    )
    assert (store / "v11").exists()
    assert any("held" in line for line in report.stores)


@pytest.mark.skipif(not Path("/proc/self").is_dir(), reason="needs /proc")
def test_real_process_read_keeps_an_entry_a_subprocess_works_in(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    held = root / "held"
    free = root / "free"
    held.mkdir()
    free.mkdir()
    age(held, 72)
    age(free, 72)
    child = subprocess.Popen(["sleep", "30"], cwd=held)
    try:
        deadline = time.time() + 5
        while time.time() < deadline and os.readlink(f"/proc/{child.pid}/cwd") != str(
            held
        ):
            time.sleep(0.05)
        refs = read_process_references()
        assert refs is not None
        report = go(host(tmp_path), refs=lambda: refs)
    finally:
        child.kill()
        child.wait()
    assert held.exists()
    assert not free.exists()
    assert report.busy == (str(held),)


def test_pnpm_store_is_kept_while_a_pnpm_command_runs(tmp_path: Path) -> None:
    make_tmp(tmp_path)
    store = tmp_path / "runs" / ".pnpm-store"
    fill_store(store, 3)
    report = go(
        host(tmp_path, ceiling_mib=1),
        percent=85.0,
        refs=lambda: ProcessReferences(
            directories=[], blobs=[], commands=["node /opt/pnpm/bin/pnpm.cjs install"]
        ),
    )
    assert (store / "v11").exists()
    assert any("held" in line for line in report.stores)


def test_a_store_whose_leaf_name_the_contract_does_not_allow_is_refused(
    tmp_path: Path,
) -> None:
    make_tmp(tmp_path)
    other = tmp_path / "runs" / "elsewhere"
    fill_store(other, 3)
    h = ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=WINDOWS,
        temp_roots=(ModelTempRoot(path=str(tmp_path / "runs" / ".tmp")),),
        store_ceilings=(
            ModelStoreCeiling(path=str(other), kind="pnpm", ceiling_mib=1),
        ),
    )
    with pytest.raises(RefusalError):
        go(h, percent=85.0)
    assert (other / "v11").exists()


def test_entry_whose_mtime_is_old_but_ctime_is_fresh_is_kept(tmp_path: Path) -> None:
    """os.utime sets mtime back 30 h but updates ctime to the real now; with now=time.time() the entry is kept."""
    root = make_tmp(tmp_path)
    entry = root / "fresh-ctime"
    entry.mkdir()
    (entry / "file.txt").write_text("x")
    real_now = time.time()
    old_stamp = real_now - 30 * HOUR
    os.utime(entry, (old_stamp, old_stamp))
    os.utime(entry / "file.txt", (old_stamp, old_stamp))
    report = run_pass(
        host(tmp_path),
        bounds(),
        now=real_now,
        uid=UID,
        dry_run=False,
        references=nothing_held,
        used_percent=used(10.0),
    )
    assert entry.exists()
    assert report.kept_count >= 1


def test_entry_removed_once_now_moves_past_its_ctime(tmp_path: Path) -> None:
    """The same entry is removed once now is moved past ctime + window."""
    root = make_tmp(tmp_path)
    entry = root / "fresh-ctime"
    entry.mkdir()
    (entry / "file.txt").write_text("x")
    real_now = time.time()
    old_stamp = real_now - 30 * HOUR
    os.utime(entry, (old_stamp, old_stamp))
    os.utime(entry / "file.txt", (old_stamp, old_stamp))
    later = real_now + 13 * HOUR
    report = run_pass(
        host(tmp_path),
        bounds(),
        now=later,
        uid=UID,
        dry_run=False,
        references=nothing_held,
        used_percent=used(10.0),
    )
    assert not entry.exists()
    assert report.removed_count == 1


def _linked_outside(tmp_path: Path, name: str, path: Path) -> None:
    """Add a link to ``path`` from a tree the pass never reads, which refreshes its change time."""
    other = tmp_path / "other-tree"
    other.mkdir(exist_ok=True)
    os.link(path, other / name)


def _change_time_cutoff() -> float:
    """A moment after every change made so far and before every later one."""
    time.sleep(0.05)
    moment = time.time()
    time.sleep(0.05)
    return moment


def _pass_with_cutoff(tmp_path: Path, cutoff: float) -> ModelRetentionPass:
    return run_pass(
        host(tmp_path),
        bounds(),
        now=cutoff + WINDOWS.retain_hours * HOUR,
        uid=UID,
        dry_run=False,
        references=nothing_held,
        used_percent=used(10.0),
    )


def _write_old(path: Path, stamp: float) -> Path:
    path.write_text("x")
    os.utime(path, (stamp, stamp))
    return path


def test_hard_linked_old_files_are_not_kept_by_a_refreshed_change_time(
    tmp_path: Path,
) -> None:
    """A link made in another tree refreshes the change time; only the modification time counts."""
    root = make_tmp(tmp_path)
    old_stamp = time.time() - 30 * HOUR
    folder = root / "ended-lane-copy"
    folder.mkdir()
    nested = _write_old(folder / "nested.txt", old_stamp)
    top = _write_old(root / "top-file", old_stamp)
    single = _write_old(root / "single-link", old_stamp)
    os.utime(folder, (old_stamp, old_stamp))
    cutoff = _change_time_cutoff()
    _linked_outside(tmp_path, "nested", nested)
    _linked_outside(tmp_path, "top", top)
    single.chmod(0o600)  # a fresh change time on a single-link file still counts
    report = _pass_with_cutoff(tmp_path, cutoff)
    assert sorted(report.removed) == [str(folder), str(top)]
    assert single.exists()
    assert (tmp_path / "other-tree" / "nested").read_text() == "x"


def test_hard_linked_file_modified_inside_the_window_keeps_its_folder(
    tmp_path: Path,
) -> None:
    root = make_tmp(tmp_path)
    old_stamp = time.time() - 30 * HOUR
    folder = root / "rewritten"
    folder.mkdir()
    nested = _write_old(folder / "nested.txt", old_stamp)
    _linked_outside(tmp_path, "nested", nested)
    os.utime(folder, (old_stamp, old_stamp))
    cutoff = _change_time_cutoff()
    nested.write_text("y")
    report = _pass_with_cutoff(tmp_path, cutoff)
    assert folder.exists()
    assert report.kept_count == 1


def test_folder_given_a_fresh_hard_linked_file_inside_the_window_stays(
    tmp_path: Path,
) -> None:
    """The linked file keeps its old modification time; the folder that received it does not."""
    root = make_tmp(tmp_path)
    old_stamp = time.time() - 30 * HOUR
    source = _write_old(tmp_path / "source", old_stamp)
    folder = root / "received-a-link"
    folder.mkdir()
    os.utime(folder, (old_stamp, old_stamp))
    cutoff = _change_time_cutoff()
    os.link(source, folder / "linked")
    report = _pass_with_cutoff(tmp_path, cutoff)
    assert (folder / "linked").exists()
    assert report.kept_count == 1


def recheck_host(root: Path) -> ModelTempRetentionHost:
    return ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=WINDOWS,
        temp_roots=(ModelTempRoot(path=str(root)),),
    )


def test_a_process_that_opens_an_entry_during_the_scan_keeps_it(tmp_path: Path) -> None:
    """The first read holds nothing; every later read names the entry: it is busy at removal and survives."""
    root = make_tmp(tmp_path)
    entry = root / "held-late"
    entry.mkdir()
    age(entry, 72)
    reads = {"n": 0}

    def refs() -> ProcessReferences:
        reads["n"] += 1
        if reads["n"] == 1:
            return ProcessReferences(directories=[], blobs=[])
        return ProcessReferences(directories=[entry], blobs=[])

    report = run_pass(
        recheck_host(root),
        bounds(),
        now=NOW,
        uid=UID,
        references=refs,
        used_percent=used(10.0),
    )
    assert entry.exists()
    assert report.busy == (str(entry),)
    assert report.removed_count == 0


def test_a_dry_run_reads_the_processes_once_and_removes_nothing(
    tmp_path: Path,
) -> None:
    """A dry run screens the whole root with the one initial read of the live processes and removes
    nothing, so it never reads again: reading again just before the removal is a real removal's check."""
    root = make_tmp(tmp_path)
    reads = {"n": 0}

    def refs() -> ProcessReferences:
        reads["n"] += 1
        return ProcessReferences(directories=[], blobs=[])

    first = root / "one"
    second = root / "two"
    for entry in (first, second):
        entry.mkdir()
        age(entry, 72)
    report = go(recheck_host(root), dry_run=True, refs=refs)
    assert reads["n"] == 1
    assert report.removed == (str(first), str(second))
    assert report.removed_count == 2
    assert first.exists()
    assert second.exists()
    assert report.dry_run is True


def test_a_process_that_opens_an_entry_between_removals_keeps_it(
    tmp_path: Path,
) -> None:
    """The shipped h053 policy keeps an entry opened after the preceding removal's holder read."""
    shipped = host_row(load_overlay(str(NODE_DIR / "overlay.yaml")), "h053")
    root = make_tmp(tmp_path)
    row = shipped.model_copy(
        update={
            "temp_roots": (
                shipped.temp_roots[0].model_copy(update={"path": str(root)}),
            ),
            "store_ceilings": (),
        }
    )
    unheld = root / "a-unheld"
    held_late = root / "b-held-late"
    unheld.mkdir()
    held_late.mkdir()
    age(unheld, 72)
    age(held_late, 72)
    reads = {"n": 0}

    def refs() -> ProcessReferences:
        reads["n"] += 1
        if reads["n"] == 3:
            return ProcessReferences(directories=[held_late], blobs=[])
        return ProcessReferences(directories=[], blobs=[])

    report = run_pass(
        row,
        bounds(),
        now=NOW,
        uid=UID,
        references=refs,
        used_percent=used(10.0),
    )
    assert report.removed == (str(unheld),)
    assert report.removed_count == 1
    assert held_late.exists()
    assert report.busy == (str(held_late),)
    assert report.busy_count == 1
    assert reads["n"] == 3


def test_used_percent_returns_larger_of_bytes_and_inode_percent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """used_percent returns the larger of the bytes percent and the inode percent."""
    from omnimarket.nodes.node_temp_retention_effect.handlers import (
        handler_temp_retention as handler_module,
    )

    class FakeDiskUsage:
        used = 100
        total = 1000

    class FakeStatvfs:
        f_files = 100
        f_ffree = 8

    monkeypatch.setattr(
        handler_module.shutil, "disk_usage", lambda _path: FakeDiskUsage()
    )
    monkeypatch.setattr(handler_module.os, "statvfs", lambda _path: FakeStatvfs())
    result = handler_module.used_percent(Path("/tmp"))
    assert result == 92.0


def lock_host(root: Path, patterns: tuple[str, ...]) -> ModelTempRetentionHost:
    return ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=WINDOWS,
        temp_roots=(ModelTempRoot(path=str(root), lock_name_patterns=patterns),),
    )


def test_a_top_level_lock_file_is_kept_and_without_the_pattern_it_is_not(
    tmp_path: Path,
) -> None:
    root = make_tmp(tmp_path)
    entry = root / "uv-setuptools-0123456789abcdef.lock"
    entry.write_text("")
    age(entry, 72)
    kept = run_pass(
        lock_host(root, (r".*\.lock",)),
        bounds(),
        now=NOW,
        uid=UID,
        references=nothing_held,
        used_percent=used(10.0),
    )
    assert entry.exists()
    assert kept.removed_count == 0
    assert kept.kept_count == 1
    # The failing control: the same file under a row with no lock pattern is removed.
    control = run_pass(
        lock_host(root, ()),
        bounds(),
        now=NOW,
        uid=UID,
        references=nothing_held,
        used_percent=used(10.0),
    )
    assert not entry.exists()
    assert control.removed_count == 1


def test_a_lock_named_file_deep_inside_an_old_entry_does_not_keep_it(
    tmp_path: Path,
) -> None:
    """OMN-26097 (2026-12-18): 371 pytest-tmp folders of ended lanes held 11.6M inodes on the runs mount
    because each held a repository copy whose uv.lock matched '.*\\.lock'. A name inside an entry is not a lock:
    only the entry's own name, or a file a live process holds locked, keeps it."""
    root = make_tmp(tmp_path)
    entry = root / "pytest-tmp-rlane-q-ended-0001c-abc123.ctx"
    repo = entry / "pytest-of-lane" / "pytest-0" / "repo"
    repo.mkdir(parents=True)
    (repo / "uv.lock").write_text("version = 1\n")
    (entry / "build.lock").write_text("")
    age(entry, 72)
    report = run_pass(
        lock_host(root, (r".*\.lock", r".*\.lck", "lock")),
        bounds(),
        now=NOW,
        uid=UID,
        references=nothing_held,
        used_percent=used(10.0),
    )
    assert not entry.exists()
    assert report.removed_count == 1
    assert report.kept_count == 0


def test_a_kernel_locked_lock_file_deep_inside_still_keeps_its_entry(
    tmp_path: Path,
) -> None:
    root = make_tmp(tmp_path)
    entry = root / "pytest-tmp-rlane-q-live-0002c-def456.ctx"
    repo = entry / "repo"
    repo.mkdir(parents=True)
    held = repo / "uv.lock"
    held.write_text("version = 1\n")
    age(entry, 72)
    info = held.lstat()

    def locked() -> ProcessReferences:
        return ProcessReferences(
            directories=[], blobs=[], locks=frozenset({(info.st_dev, info.st_ino)})
        )

    kept = go(lock_host(root, (r".*\.lock",)), refs=locked)
    assert entry.exists()
    assert kept.removed_count == 0
    assert kept.kept_count == 1


def test_a_file_with_a_kernel_lock_keeps_its_entry(tmp_path: Path) -> None:
    root = make_tmp(tmp_path)
    entry = root / "job"
    entry.mkdir()
    target = entry / "data"
    target.write_text("x")
    age(entry, 72)
    info = target.lstat()

    def locked() -> ProcessReferences:
        return ProcessReferences(
            directories=[], blobs=[], locks=frozenset({(info.st_dev, info.st_ino)})
        )

    kept = go(lock_host(root, ()), refs=locked)
    assert entry.exists()
    assert kept.kept_count == 1
    assert go(lock_host(root, ())).removed_count == 1
    assert not entry.exists()


def test_the_real_process_read_lists_a_file_locked_with_flock(tmp_path: Path) -> None:
    import fcntl

    target = tmp_path / "held.lock"
    with target.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        info = target.lstat()
        refs = read_process_references()
        assert refs is not None
        assert (info.st_dev, info.st_ino) in refs.locks
    refs_after = read_process_references()
    assert refs_after is not None
    assert (info.st_dev, info.st_ino) not in refs_after.locks


def test_an_unreadable_kernel_lock_table_refuses_the_process_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_text = Path.read_text

    def refuse_locks(path: Path, *, encoding: str | None = None) -> str:
        if path == Path("/proc/locks"):
            raise PermissionError(path)
        return read_text(path, encoding=encoding)

    monkeypatch.setattr(Path, "read_text", refuse_locks)
    refused = read_process_references() is None
    assert refused


def test_temp_retention_refused_non_directory_store_root_is_reported(
    tmp_path: Path,
) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / ".tmp").write_text("a file, not a directory")
    report = go(host(tmp_path))
    assert len(report.refused) == 1
    assert "not a directory" in report.refused[0]
    assert (runs / ".tmp").read_text() == "a file, not a directory"
    assert not report.errors


def test_temp_retention_refused_non_directory_does_not_fail_the_unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / ".tmp").write_text("a file, not a directory")
    h = host(tmp_path).model_copy(update={"store_ceilings": ()})
    overlay = tmp_path / "overlay.json"
    overlay.write_text(ModelTempRetentionOverlay(hosts=(h,)).model_dump_json())
    monkeypatch.setattr(
        runtime_temp_retention,
        "HandlerTempRetention",
        partial(
            handler_temp_retention.HandlerTempRetention,
            now=lambda: NOW,
            references=nothing_held,
        ),
    )
    argv = ["run", "--host", h.name, "--overlay", str(overlay), "--dry-run"]
    assert runtime_temp_retention.main(argv) == 0
    captured = capsys.readouterr()
    report = ModelRetentionPass.model_validate_json(captured.out)
    assert len(report.refused) == 1
    assert not report.errors
    assert "REFUSED:" in captured.err
    assert "not a directory" in captured.err


@pytest.mark.parametrize("foreign", [True, False])
def test_another_users_files_in_an_old_entry_keep_it_without_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, foreign: bool
) -> None:
    """A test had run a tool as root and left its files; the pass reported them as errors 288 times a day (OMN-28189)."""
    root = make_tmp(tmp_path)
    old = root / "garbage-1"
    left = old / "home" / "table.yaml"
    left.parent.mkdir(parents=True)
    left.write_text("x")
    age(old, 100)
    real = os.lstat

    def lstat(path: object) -> object:
        info = real(path)
        if foreign and str(path) == str(left):
            return os.stat_result((*info[:4], UID + 1, *info[5:]))
        return info

    def refuse(path: Path, uid: int) -> None:
        raise PermissionError(1, "Operation not permitted", str(left))

    monkeypatch.setattr(handler_temp_retention, "_remove", refuse)
    monkeypatch.setattr(handler_temp_retention.os, "lstat", lstat)
    report = go(host(tmp_path))
    assert old.exists()
    assert report.kept_count == (1 if foreign else 0)
    assert len(report.errors) == (0 if foreign else 1)
