# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader of ended jobs and own work, and the executor of the removal (OMN-28167, AC172).

Real folders and real git repositories under ``tmp_path``; the ledger and the process list are faked.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.models.model_host_disk_decision import (
    EnumHostDiskReason,
    ModelHostDiskCommand,
    ModelHostDiskDecisionRequest,
    ModelHostDiskEvictTarget,
    ModelHostDiskHostReading,
    ModelHostDiskPolicy,
)
from omnimarket.models.model_host_disk_orchestrator import (
    EnumHostDiskFailureReason,
    ModelHostDiskEvictCompleted,
    ModelHostDiskEvictFailed,
    ModelHostDiskEvictRequested,
)
from omnimarket.models.model_host_disk_reading import (
    ModelDiskClassReading,
    ModelDiskGroup,
    ModelHostDiskVolume,
)
from omnimarket.nodes.node_host_disk_decision_compute.handlers.handler_host_disk_decision import (
    decide_host_disk,
    folder_is_kept,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark as watermark_module,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict import (
    HandlerHostDiskEvict,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_classes import (
    HostDiskClassReader,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelHostDiskEvictInput,
    ModelJobReadingSettings,
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
PATTERN = r"rlane-(?P<job>.+)-[0-9a-f]{6}(?:\.ctx)?"
own_work_verdict = HandlerLabDiskWatermark.own_work_verdict
ended_and_open_jobs = HandlerLabDiskWatermark.ended_and_open_jobs
folder_refusal = HandlerHostDiskEvict.folder_refusal


def _settings(**changes: Any) -> ModelJobReadingSettings:
    values: dict[str, Any] = {
        "classes": ("lab_run",),
        "job_name_patterns": (PATTERN,),
        "ledger_reader": "host-retention",
        "ledger_window_hours": 720,
        "folder_scan_seconds": 60,
        "git_timeout_seconds": 30,
        "skip_folder_names": ("node_modules",),
        "total_scan_seconds": 200,
    }
    return ModelJobReadingSettings(**(values | changes))


class _Rows:
    """The ledger: open claims and TERMINAL rows, or unread."""

    def __init__(
        self,
        *,
        open_claims: Sequence[tuple[str, str]] = (),
        terminal: Sequence[str] = (),
        unread: bool = False,
        other_rows: Sequence[str] = (),
        other_claim_lines: Sequence[str] = (),
    ) -> None:
        self.open = list(open_claims)
        self.terminal = list(terminal)
        self.other_rows = list(other_rows)
        self.other_claim_lines = list(other_claim_lines)
        self.unread = unread
        self.asked: list[str] = []

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        if self.unread:
            raise LedgerReadError("unread")
        return (
            f"open-claims since=x claims=1 open={len(self.open)}",
            *(
                f"OPEN-CLAIM lane={lane} claim=x ticket={ticket} pr=none newest-row=x"
                for lane, ticket in self.open
            ),
            *self.other_claim_lines,
        )

    def rows(
        self, *, reader: str, window_hours: int, **filters: Any
    ) -> tuple[str, ...]:
        self.asked.extend(filters["lanes"])
        return tuple(
            f"2026-12-30T01:00:00Z | TERMINAL | lane={lane} | ticket=OMN-1 | done"
            for lane in self.terminal
            if lane in filters["lanes"]
        ) + tuple(self.other_rows)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        env=scrub_git_location_env(),
        check=True,
        capture_output=True,
    )


def _pushed_repo(folder: Path, remotes: Path) -> Path:
    """A clone at ``folder`` with one commit that is on its remote, kept under ``remotes``."""
    folder.mkdir(parents=True)
    remote = remotes / f"{folder.parent.name}-{folder.name}.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", str(remote)],
        env=scrub_git_location_env(),
        check=True,
    )
    _git(folder, "init", "-q", "-b", "main")
    (folder / "a").write_text("a", encoding="utf-8")
    _git(folder, "add", "a")
    _git(folder, "commit", "-q", "-m", "a")
    _git(folder, "remote", "add", "origin", str(remote))
    _git(folder, "push", "-q", "origin", "main")
    return folder


@pytest.mark.parametrize(
    ("complete", "repos", "verdict"),
    [
        (True, (), False),
        (False, (), None),
        (True, ((True, 0, 0, 0),), False),
        (True, ((True, 1, 0, 0),), True),
        (True, ((True, 0, 1, 0),), True),
        (True, ((True, 0, 0, 1),), True),
        (False, ((True, 0, 0, 1),), True),
        (True, ((False, 0, 0, 0),), None),
        (True, ((False, 0, 0, 0), (True, 0, 0, 2)), True),
    ],
)
def test_temp_retention_by_fill_own_work_verdict(
    complete: bool,
    repos: tuple[tuple[bool, int, int, int], ...],
    verdict: bool | None,
) -> None:
    assert own_work_verdict(complete, repos) is verdict


def test_temp_retention_by_fill_an_open_claim_is_never_an_ended_job() -> None:
    ended, open_names = ended_and_open_jobs(
        ("lane-a", "lane-b", "lane-a", ""), (("lane-b", "OMN-2"), ("", " "))
    )
    assert ended == ("lane-a",)
    assert open_names == ("OMN-2", "lane-b")


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"name": ""}, "not one folder name"),
        ({"name": ".."}, "not one folder name"),
        ({"name": "a/b"}, "not one folder name"),
        ({"is_symlink": True}, "symlink"),
        ({"held": True}, "held by a process"),
        ({"own_work": True}, "own work"),
        ({"own_work": None}, "own work not checked"),
        ({"open_names": frozenset({"x"})}, "open claim"),
        ({"owner": "lane-b", "open_names": frozenset({"lane-b"})}, "open claim"),
        ({}, ""),
    ],
)
def test_temp_retention_by_fill_folder_refusal(
    changes: dict[str, Any], why: str
) -> None:
    values: dict[str, Any] = {
        "name": "x",
        "is_symlink": False,
        "held": False,
        "own_work": False,
        "open_names": frozenset(),
        "owner": "",
    }
    assert folder_refusal(**(values | changes)) == why


def test_temp_retention_by_fill_the_jobs_of_the_folders_are_asked_for() -> None:
    rows = _Rows(terminal=("lane-a", "OMN-9"), open_claims=(("lane-c", "OMN-3"),))
    found = _reader(rows).jobs(("rlane-lane-a-0a1b2c.ctx", "OMN-9"), _settings())
    assert found == (("OMN-9", "lane-a"), ("OMN-3", "lane-c"))
    assert sorted(rows.asked) == ["OMN-9", "lane-a"]


def test_temp_retention_by_fill_an_unread_ledger_names_no_job() -> None:
    assert _reader(_Rows(unread=True)).jobs(("x",), _settings()) is None


def test_temp_retention_by_fill_own_work_of_real_repositories(tmp_path: Path) -> None:
    reader = _reader(_Rows())
    remotes = tmp_path / "remotes"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert reader.own_work(empty, _settings()) is False
    pushed = tmp_path / "pushed"
    _pushed_repo(pushed / "repo", remotes)
    assert reader.own_work(pushed, _settings()) is False
    untracked = tmp_path / "untracked"
    (_pushed_repo(untracked / "repo", remotes) / "new").write_text("n", "utf-8")
    assert reader.own_work(untracked, _settings()) is True
    changed = tmp_path / "changed"
    (_pushed_repo(changed / "repo", remotes) / "a").write_text("b", "utf-8")
    assert reader.own_work(changed, _settings()) is True
    unpushed = tmp_path / "unpushed"
    repo = _pushed_repo(unpushed / "repo", remotes)
    (repo / "a").write_text("b", encoding="utf-8")
    _git(repo, "commit", "-qam", "b")
    assert reader.own_work(unpushed, _settings()) is True
    broken = tmp_path / "broken"
    (broken / "repo").mkdir(parents=True)
    (broken / "repo" / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
    assert reader.own_work(broken, _settings()) is None


def test_temp_retention_by_fill_verdict_with_loose_files_and_no_repo() -> None:
    assert own_work_verdict(True, (), loose_files=True) is None
    assert own_work_verdict(True, (), loose_files=False) is False
    assert own_work_verdict(True, ((True, 0, 0, 0),), loose_files=True) is False
    assert own_work_verdict(True, ((True, 1, 0, 0),), loose_files=True) is True


def test_temp_retention_by_fill_a_file_without_a_repository_is_not_known(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "loose"
    folder.mkdir()
    (folder / "only").write_text("x", encoding="utf-8")
    assert _reader(_Rows()).own_work(folder, _settings()) is None


def test_temp_retention_by_fill_own_work_of_real_repositories_ignores_loose_files(
    tmp_path: Path,
) -> None:
    pushed = tmp_path / "pushed"
    _pushed_repo(pushed / "repo", tmp_path / "remotes")
    (pushed / "beside").write_text("x", encoding="utf-8")
    assert _reader(_Rows()).own_work(pushed, _settings()) is False
    assert own_work_verdict(True, ((True, 0, 0, 0),), loose_files=True) is False


def test_temp_retention_by_fill_a_file_two_levels_down_is_not_known(
    tmp_path: Path,
) -> None:
    deep = tmp_path / "loose" / "a" / "b"
    deep.mkdir(parents=True)
    (deep / "only").write_text("x", encoding="utf-8")
    assert _reader(_Rows()).own_work(tmp_path / "loose", _settings()) is None


def test_temp_retention_by_fill_a_link_without_a_repository_is_not_known(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "loose"
    folder.mkdir()
    (folder / "target").mkdir()
    (folder / "only").symlink_to(folder / "target")
    assert _reader(_Rows()).own_work(folder, _settings()) is None


def test_temp_retention_by_fill_only_empty_folders_is_false(
    tmp_path: Path,
) -> None:
    (tmp_path / "empty" / "a" / "b").mkdir(parents=True)
    assert _reader(_Rows()).own_work(tmp_path / "empty", _settings()) is False


def test_temp_retention_by_fill_only_a_skipped_folder_is_not_known(
    tmp_path: Path,
) -> None:
    skipped = tmp_path / "loose" / "node_modules"
    skipped.mkdir(parents=True)
    (skipped / "only").write_text("x", encoding="utf-8")
    assert _reader(_Rows()).own_work(tmp_path / "loose", _settings()) is None


def test_temp_retention_by_fill_a_pushed_repo_with_a_loose_file_beside_it(
    tmp_path: Path,
) -> None:
    pushed = tmp_path / "pushed"
    _pushed_repo(pushed / "repo", tmp_path / "remotes")
    (pushed / "loose").write_text("x", encoding="utf-8")
    assert _reader(_Rows()).own_work(pushed, _settings()) is False


def test_temp_retention_by_fill_an_ended_job_with_a_file_is_not_removed(
    tmp_path: Path,
) -> None:
    name = "rlane-lane-a-0a1b2c"
    (tmp_path / name).mkdir()
    (tmp_path / name / "only").write_text("x", encoding="utf-8")
    result = _executor(tmp_path, _Rows(terminal=("lane-a",))).handle(
        _request(_command(name))
    )
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert result.evicted_count == 0
    assert (tmp_path / name / "only").exists()


def test_temp_retention_by_fill_an_ended_job_that_is_empty_is_removed(
    tmp_path: Path,
) -> None:
    name = "rlane-lane-a-0a1b2c"
    (tmp_path / name).mkdir()
    result = _executor(tmp_path, _Rows(terminal=("lane-a",))).handle(
        _request(_command(name))
    )
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert result.evicted_count == 1
    assert not (tmp_path / name).exists()


def test_temp_retention_by_fill_a_linked_tree_counts_only_its_own_head(
    tmp_path: Path,
) -> None:
    clone = _pushed_repo(tmp_path / "clone", tmp_path / "remotes")
    _git(clone, "switch", "-q", "-c", "other")
    (clone / "a").write_text("o", encoding="utf-8")
    _git(clone, "commit", "-qam", "unpushed on another branch")
    _git(clone, "switch", "-q", "main")
    folder = tmp_path / "lane"
    folder.mkdir()
    _git(clone, "worktree", "add", "-q", "--detach", str(folder / "repo"), "main")
    assert _reader(_Rows()).own_work(folder, _settings()) is False
    assert _reader(_Rows()).own_work(clone, _settings()) is True


def test_temp_retention_by_fill_a_scan_past_its_time_is_not_checked(
    tmp_path: Path,
) -> None:
    ticks = iter(range(0, 10_000, 100))
    reader = _reader(_Rows(), monotonic=lambda: float(next(ticks)))
    assert reader.own_work(tmp_path, _settings()) is None


def _target(name: str, revision: str = "") -> ModelHostDiskEvictTarget:
    return ModelHostDiskEvictTarget(
        package=name,
        revision=revision,
        bytes=10,
        reason=EnumHostDiskReason.DRIVE_OVER_FILL,
    )


def _command(*names: str, host: str = "host-a", **changes: Any) -> ModelHostDiskCommand:
    values: dict[str, Any] = {
        "host_name": host,
        "class_name": "lab_run",
        "reason": EnumHostDiskReason.DRIVE_OVER_FILL,
        "targets": tuple(_target(n) for n in names),
        "reading_read_at": NOW,
        "idempotency_key": f"{host}|lab_run|x",
    }
    return ModelHostDiskCommand(**(values | changes))


def _request(
    command: ModelHostDiskCommand, *, practice: bool = False, late: bool = False
) -> ModelHostDiskEvictRequested:
    return ModelHostDiskEvictRequested(
        run_id="r",
        idempotency_key=command.idempotency_key,
        practice_mode=practice,
        deadline_at=NOW - timedelta(seconds=1) if late else NOW + timedelta(hours=1),
        command=command,
    )


def _reader(rows: _Rows, **wiring: Any) -> HandlerLabDiskWatermark:
    return HandlerLabDiskWatermark(ledger_rows_from=lambda _: rows, **wiring)


class _Container:
    def __init__(self, checks: object) -> None:
        self.checks = checks

    def get_service(self, protocol: type) -> Any:
        return self.checks


def _wired(checks: object) -> HandlerHostDiskEvict:
    handler = HandlerHostDiskEvict(cast("Any", _Container(checks)))
    handler.now = lambda: NOW
    return handler


class _Executor:
    """The executor with the watermark handler as its folder checks, as one host wires it."""

    def __init__(
        self, root: Path, rows: _Rows | None, held: tuple[Path, ...] | None
    ) -> None:
        references = None if held is None else ProcessReferences(directories=list(held))
        self.root = root
        self.inner = _wired(
            _reader(
                rows or _Rows(),
                classes=HostDiskClassReader(process_references=lambda: references),
            )
        )

    def handle(self, request: ModelHostDiskEvictRequested) -> Any:
        return self.inner.handle(
            ModelHostDiskEvictInput(
                evict=request,
                host_name="host-a",
                roots={"lab_run": str(self.root)},
                job_reading=_settings(),
            )
        )


def _executor(
    root: Path, rows: _Rows | None = None, *, held: tuple[Path, ...] | None = ()
) -> _Executor:
    """``held`` is the paths a process works in; None is an unreadable process list."""
    return _Executor(root, rows, held)


def _folders(root: Path, *names: str) -> None:
    for name in names:
        (root / name).mkdir(parents=True)


def _empty_folders(root: Path, *names: str) -> None:
    for name in names:
        (root / name).mkdir(parents=True)


def test_temp_retention_by_fill_practice_mode_removes_nothing(tmp_path: Path) -> None:
    _empty_folders(tmp_path, "old")
    result = _executor(tmp_path).handle(_request(_command("old"), practice=True))
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert (result.evicted_count, result.bytes_freed) == (1, 0)
    assert (tmp_path / "old").exists()


def test_temp_retention_by_fill_removes_only_what_passes_every_check(
    tmp_path: Path,
) -> None:
    root = tmp_path / "runs"
    _empty_folders(root, "old", "rlane-open-0a1b2c", "held", "read-only/inner")
    (_pushed_repo(root / "work" / "repo", tmp_path / "remotes") / "new").write_text(
        "n", "utf-8"
    )
    (root / "link").symlink_to(root / "old")
    os.chmod(root / "read-only" / "inner", 0o500)
    executor = _executor(
        root, _Rows(open_claims=(("open", "OMN-1"),)), held=(root / "held",)
    )
    result = executor.handle(
        _request(
            _command(
                "old",
                "rlane-open-0a1b2c",
                "held",
                "work",
                "link",
                "read-only",
                "gone",
                "../remotes",
            )
        )
    )
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert (result.evicted_count, result.bytes_freed) == (2, 20)
    assert not (root / "old").exists()
    assert not (root / "read-only").exists()
    for kept in ("rlane-open-0a1b2c", "held", "work", "link"):
        assert os.path.lexists(root / kept), kept
    assert (tmp_path / "remotes").exists()
    for note in (
        "rlane-open-0a1b2c: kept, open claim",
        "held: kept, held by a process",
        "work: kept, own work",
        "link: kept, symlink",
        "gone: already gone",
        "../remotes: kept, not one folder name",
    ):
        assert note in result.detail


def test_temp_retention_by_fill_a_command_twice_removes_once(tmp_path: Path) -> None:
    _empty_folders(tmp_path, "old")
    executor = _executor(tmp_path)
    first = executor.handle(_request(_command("old")))
    second = executor.handle(_request(_command("old")))
    assert isinstance(first, ModelHostDiskEvictCompleted)
    assert isinstance(second, ModelHostDiskEvictCompleted)
    assert (first.evicted_count, second.evicted_count) == (1, 0)


def test_temp_retention_by_fill_an_unreadable_process_list_keeps_all(
    tmp_path: Path,
) -> None:
    _folders(tmp_path, "old")
    result = _executor(tmp_path, held=None).handle(_request(_command("old")))
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert result.evicted_count == 0
    assert (tmp_path / "old").exists()


@pytest.mark.parametrize(
    ("request_", "rows", "why"),
    [
        (_request(_command("old", host="host-b")), _Rows(), "not for host"),
        (_request(_command("old"), late=True), _Rows(), "past its deadline"),
        (
            _request(_command("old", class_name="worktrees")),
            _Rows(),
            "no root declared",
        ),
        (
            _request(_command("old", prune_to_bytes=1)),
            _Rows(),
            "not a command of whole folders",
        ),
        (
            _request(_command(targets=(_target("old", revision="1"),))),
            _Rows(),
            "not a command of whole folders",
        ),
        (_request(_command("old")), _Rows(unread=True), "ledger could not be read"),
    ],
)
def test_temp_retention_by_fill_a_bad_command_is_refused_whole(
    tmp_path: Path,
    request_: ModelHostDiskEvictRequested,
    rows: _Rows,
    why: str,
) -> None:
    _folders(tmp_path, "old")
    result = _executor(tmp_path, rows).handle(request_)
    assert isinstance(result, ModelHostDiskEvictFailed)
    assert result.reason is EnumHostDiskFailureReason.REFUSED
    assert why in result.detail
    assert (tmp_path / "old").exists()


def test_temp_retention_by_fill_a_removal_that_errors_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _empty_folders(tmp_path, "old")

    def refuse(path: Path) -> None:
        raise PermissionError(path)

    monkeypatch.setattr(HandlerHostDiskEvict, "delete", staticmethod(refuse))
    result = _executor(tmp_path).handle(_request(_command("old")))
    assert isinstance(result, ModelHostDiskEvictFailed)
    assert result.reason is EnumHostDiskFailureReason.EFFECT_ERROR
    assert "old: PermissionError" in result.detail


def test_temp_retention_by_fill_the_decision_keeps_an_open_claims_tree() -> None:
    def kept(open_jobs: frozenset[str], owner: str | None = None) -> bool:
        return folder_is_kept(
            name="lane-a",
            owner=owner,
            held_copies=0,
            own_work=False,
            ended_jobs=frozenset({"job"}),
            open_jobs=open_jobs,
            keep_patterns=(),
        )

    assert kept(frozenset({"lane-a"}))
    assert kept(frozenset({"job"}), "job")
    assert not kept(frozenset({"other"}))


def _overlay(
    tmp_path: Path, *, job_reading: bool = True, volumes: tuple[str, ...] = ("/",)
) -> Path:
    runs = tmp_path / "runs"
    _empty_folders(runs, "rlane-done-0a1b2c", "rlane-open-0a1b2c")
    (_pushed_repo(runs / "dirty" / "repo", tmp_path / "remotes") / "new").write_text(
        "n", "utf-8"
    )
    reading: dict[str, Any] = {
        "tolerance_percent": 2,
        "bus_lane": "dev",
        "read_topic": "onex.evt.omnimarket.host-disk-read.v1",
        "failed_topic": "onex.evt.omnimarket.host-disk-read-failed.v1",
        "max_groups_per_class": 200,
        "interval_seconds": 300,
    }
    if job_reading:
        # A clone is taken only where its borrowers can be searched for (OMN-28934).
        reading["job_reading"] = _settings(
            borrower_search_roots=(str(runs),)
        ).model_dump(mode="json")
    path = tmp_path / "overlay.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "host-a",
                        "scheduler": "systemd-user",
                        "reading_file": str(tmp_path / "reading.json"),
                        "admission_floor_gb": 0.000001,
                        "volumes": [
                            {"path": path, "warn_percent": 80, "page_percent": 90}
                            for path in volumes
                        ],
                        "class_roots": [{"name": "lab_run", "path": str(runs)}],
                    }
                ],
                "reading": reading,
            }
        ),
        encoding="utf-8",
    )
    return path


def _read_host(
    tmp_path: Path,
    rows: _Rows,
    *,
    job_reading: bool = True,
    references: ProcessReferences | None = None,
    volumes: tuple[str, ...] = ("/",),
) -> Any:
    live = references or ProcessReferences()
    handler = HandlerLabDiskWatermark(
        usage=lambda _: Usage(10**12, 9 * 10**11, 10**11),
        now=lambda: NOW,
        classes=HostDiskClassReader(process_references=lambda: live),
        cleanup_units=lambda: (),
        ledger_rows_from=lambda _: rows,
    )
    return handler.handle(
        ModelLabDiskWatermarkRequest(
            host_name="host-a",
            overlay_file=str(
                _overlay(tmp_path, job_reading=job_reading, volumes=volumes)
            ),
            dry_run=True,
        )
    ).host_disk


def _own_work(read: Any) -> dict[str, bool | None]:
    return {
        g.package: g.own_work
        for c in read.classes
        if c.class_name == "lab_run"
        for g in c.groups
    }


def test_temp_retention_by_fill_the_reading_carries_jobs_and_own_work(
    tmp_path: Path,
) -> None:
    read = _read_host(
        tmp_path, _Rows(terminal=("done",), open_claims=(("open", "OMN-1"),))
    )
    assert read.ended_jobs == ("done",)
    assert read.open_jobs == ("OMN-1", "open")
    assert _own_work(read) == {
        "rlane-done-0a1b2c": False,
        "rlane-open-0a1b2c": False,
        "dirty": True,
    }


@pytest.mark.parametrize(
    ("unread", "job_reading"),
    [(True, True), (False, False)],
)
def test_temp_retention_by_fill_without_the_ledger_or_settings_nothing_is_checked(
    tmp_path: Path, unread: bool, job_reading: bool
) -> None:
    rows = _Rows(terminal=("done",), unread=unread)
    read = _read_host(tmp_path, rows, job_reading=job_reading)
    assert read.ended_jobs == ()
    assert set(_own_work(read).values()) == {None}


def test_temp_retention_by_fill_a_read_decide_and_practice_pass_removes_nothing(
    tmp_path: Path,
) -> None:
    rows = _Rows(terminal=("done",), open_claims=(("open", "OMN-1"),))
    read = _read_host(tmp_path, rows, volumes=("/", str(tmp_path)))
    policy = ModelHostDiskPolicy.model_validate(
        {
            "max_reading_age_seconds": 3600,
            "defaults": {"floor_free_bytes": 1},
            "fill": {
                "classes": ["lab_run"],
                "start_used_fraction": 0.7,
                "fail_used_fraction": 0.75,
                "large_folder_bytes": 1 << 40,
                "job_name_patterns": [PATTERN],
            },
        }
    )
    decision = decide_host_disk(
        ModelHostDiskDecisionRequest(
            now=NOW,
            policy=policy,
            readings=(
                ModelHostDiskHostReading.model_validate(read, from_attributes=True),
            ),
        )
    )
    (command,) = decision.commands
    assert [t.package for t in command.targets] == ["rlane-done-0a1b2c"]
    result = _executor(tmp_path / "runs", rows).handle(_request(command, practice=True))
    assert result.evicted_count == 1
    assert (tmp_path / "runs" / "rlane-done-0a1b2c").exists()


def test_temp_retention_by_fill_an_executor_with_no_checks_refuses(
    tmp_path: Path,
) -> None:
    result = _wired(None).handle(
        ModelHostDiskEvictInput(
            evict=_request(_command("old")),
            host_name="host-a",
            roots={"lab_run": str(tmp_path)},
            job_reading=_settings(),
        )
    )
    assert isinstance(result, ModelHostDiskEvictFailed)
    assert "no folder checks" in result.detail


def test_temp_retention_by_fill_only_a_terminal_row_ends_a_job() -> None:
    rows = _Rows(
        other_rows=("2026-12-30T01:00:00Z | STATUS | lane=lane-a | ticket=OMN-1",)
    )
    assert _reader(rows).jobs(("lane-a",), _settings()) == ((), ())


def test_temp_retention_by_fill_only_an_open_claim_line_opens_a_job() -> None:
    rows = _Rows(other_claim_lines=("CLOSED-CLAIM lane=lane-z ticket=OMN-9",))
    assert _reader(rows).jobs(("x",), _settings()) == ((), ())


def test_temp_retention_by_fill_an_unreadable_folder_is_not_checked(
    tmp_path: Path,
) -> None:
    closed = tmp_path / "closed"
    closed.mkdir()
    closed.chmod(0)
    try:
        assert _reader(_Rows()).own_work(tmp_path, _settings()) is None
    finally:
        closed.chmod(0o700)


def test_temp_retention_by_fill_a_skipped_folder_name_is_not_searched(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "lane"
    repo = _pushed_repo(folder / "node_modules" / "repo", tmp_path / "remotes")
    (repo / "new").write_text("n", "utf-8")
    assert _reader(_Rows()).own_work(folder, _settings()) is None
    assert _reader(_Rows()).own_work(folder, _settings(skip_folder_names=())) is True


@pytest.mark.parametrize("staged", [True, False])
def test_temp_retention_by_fill_a_clone_with_a_tree_elsewhere_is_not_clear(
    tmp_path: Path, staged: bool
) -> None:
    folder = tmp_path / "holder"
    clone = _pushed_repo(folder / "repo", tmp_path / "remotes")
    elsewhere = tmp_path / "elsewhere"
    _git(clone, "worktree", "add", "-q", "--detach", str(elsewhere), "main")
    if staged:
        (elsewhere / "a").write_text("staged", encoding="utf-8")
        _git(elsewhere, "add", "a")
    assert _reader(_Rows()).own_work(folder, _settings()) is not False


@pytest.mark.parametrize("where", ["holder/tree", "elsewhere"])
def test_temp_retention_by_fill_a_registered_tree_that_is_gone_is_not_clear(
    tmp_path: Path, where: str
) -> None:
    folder = tmp_path / "holder"
    clone = _pushed_repo(folder / "repo", tmp_path / "remotes")
    tree = tmp_path / where
    _git(clone, "worktree", "add", "-q", "--detach", str(tree), "main")
    tree.rename(tmp_path / "moved-away")
    assert _reader(_Rows()).own_work(folder, _settings()) is not False


def test_temp_retention_by_fill_a_tree_registry_that_cannot_be_read_is_not_clear(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "holder"
    clone = _pushed_repo(folder / "repo", tmp_path / "remotes")
    reader = _reader(_Rows())
    clear = reader.own_work(folder, _settings())
    (clone / ".git" / "worktrees" / "broken" / "gitdir").mkdir(parents=True)
    unread = reader.own_work(folder, _settings())
    assert clear is False
    assert unread is not False


def test_temp_retention_by_fill_a_tree_inside_the_same_folder_is_read(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "holder"
    clone = _pushed_repo(folder / "repo", tmp_path / "remotes")
    _git(clone, "worktree", "add", "-q", "--detach", str(folder / "tree"), "main")
    assert _reader(_Rows()).own_work(folder, _settings()) is False
    (folder / "tree" / "a").write_text("staged", encoding="utf-8")
    _git(folder / "tree", "add", "a")
    assert _reader(_Rows()).own_work(folder, _settings()) is True


@pytest.mark.parametrize(
    "refs",
    [
        lambda root: ProcessReferences(directories=[root / "old" / "deep" / "er"]),
        lambda root: ProcessReferences(blobs=[f"run --out {root / 'old'}/log"]),
    ],
    ids=["a process deeper inside", "a command text"],
)
def test_temp_retention_by_fill_the_executor_keeps_a_held_folder(
    tmp_path: Path, refs: Any
) -> None:
    _folders(tmp_path, "old")
    references = refs(tmp_path)
    handler = _wired(
        _reader(
            _Rows(),
            classes=HostDiskClassReader(process_references=lambda: references),
        )
    )
    result = handler.handle(
        ModelHostDiskEvictInput(
            evict=_request(_command("old")),
            host_name="host-a",
            roots={"lab_run": str(tmp_path)},
            job_reading=_settings(),
        )
    )
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert result.evicted_count == 0
    assert "old: kept, held by a process" in result.detail
    assert (tmp_path / "old").exists()


RUN = "rlane-done-0a1b2c"


@pytest.mark.parametrize("kept", [RUN, f"{RUN}.ctx"])
def test_temp_retention_by_fill_the_executor_keeps_a_run_and_context_together(
    tmp_path: Path, kept: str
) -> None:
    _folders(tmp_path, RUN, f"{RUN}.ctx")
    result = _executor(tmp_path, held=(tmp_path / kept,)).handle(
        _request(_command(RUN, f"{RUN}.ctx"))
    )
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert result.evicted_count == 0
    assert (tmp_path / RUN).exists()
    assert (tmp_path / f"{RUN}.ctx").exists()


@pytest.mark.parametrize("named", [RUN, f"{RUN}.ctx"])
def test_temp_retention_by_fill_half_a_unit_is_never_removed(
    tmp_path: Path, named: str
) -> None:
    _folders(tmp_path, RUN, f"{RUN}.ctx")
    result = _executor(tmp_path).handle(_request(_command(named)))
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert result.evicted_count == 0
    assert (tmp_path / named).exists()


def test_temp_retention_by_fill_a_whole_unit_is_removed(tmp_path: Path) -> None:
    _empty_folders(tmp_path, RUN, f"{RUN}.ctx")
    result = _executor(tmp_path).handle(_request(_command(RUN, f"{RUN}.ctx")))
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert (result.evicted_count, result.bytes_freed) == (2, 20)
    assert list(tmp_path.iterdir()) == []


def test_temp_retention_by_fill_the_reading_does_not_scan_a_held_folder(
    tmp_path: Path,
) -> None:
    held = tmp_path / "runs" / "dirty"
    read = _read_host(
        tmp_path,
        _Rows(),
        references=ProcessReferences(directories=[held]),
    )
    assert _own_work(read)["dirty"] is None


def test_temp_retention_by_fill_the_reading_states_the_volume_of_each_class(
    tmp_path: Path,
) -> None:
    read = _read_host(tmp_path, _Rows(), volumes=("/", str(tmp_path)))
    assert {c.class_name: c.volume_path for c in read.classes}["lab_run"] == str(
        tmp_path
    )


def test_temp_retention_by_fill_a_root_on_another_filesystem_states_no_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watermark_module, "_same_filesystem", lambda *_: False)
    read = _read_host(tmp_path, _Rows(), volumes=("/", str(tmp_path)))
    assert {c.volume_path for c in read.classes} == {""}


@pytest.mark.parametrize(
    ("how", "why"),
    [
        ("process", "held by a process"),
        ("claim", "open claim"),
        ("own work", "own work"),
        ("ledger", "the ledger could not be read"),
    ],
)
def test_temp_retention_by_fill_a_folder_taken_into_use_between_removals_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, why: str
) -> None:
    root = tmp_path / "runs"
    _empty_folders(root, "a")
    repo = _pushed_repo(root / "b" / "repo", tmp_path / "remotes")
    held: list[Path] = []
    rows = _Rows()
    checks = _reader(
        rows,
        classes=HostDiskClassReader(
            process_references=lambda: ProcessReferences(directories=list(held))
        ),
    )
    real = HandlerHostDiskEvict.delete

    def removed_then_used(path: Path) -> None:
        real(path)
        if how == "process":
            held.append(root / "b")
        elif how == "claim":
            rows.open.append(("b", "OMN-1"))
        elif how == "own work":
            (repo / "new").write_text("new", encoding="utf-8")
        elif how == "ledger":
            rows.unread = True

    monkeypatch.setattr(HandlerHostDiskEvict, "delete", staticmethod(removed_then_used))

    result = _wired(checks).handle(
        ModelHostDiskEvictInput(
            evict=_request(_command("a", "b")),
            host_name="host-a",
            roots={"lab_run": str(root)},
            job_reading=_settings(),
        )
    )

    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert result.evicted_count == 1
    assert not (root / "a").exists()
    assert (root / "b").exists()
    assert f"b: kept, {why}" in result.detail


def test_temp_retention_by_fill_what_processes_hold_is_read_after_the_walks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _folders(tmp_path, RUN, f"{RUN}.ctx")
    held: list[Path] = []
    checks = _reader(
        _Rows(),
        classes=HostDiskClassReader(
            process_references=lambda: ProcessReferences(directories=list(held))
        ),
    )
    real = checks.own_work

    def walk_then_used(folder: Path, settings: Any) -> bool | None:
        result = real(folder, settings)
        if folder == tmp_path / RUN:
            held.append(tmp_path / f"{RUN}.ctx")
        return result

    monkeypatch.setattr(checks, "own_work", walk_then_used)

    result = _wired(checks).handle(
        ModelHostDiskEvictInput(
            evict=_request(_command(RUN, f"{RUN}.ctx")),
            host_name="host-a",
            roots={"lab_run": str(tmp_path)},
            job_reading=_settings(),
        )
    )

    assert result.evicted_count == 0
    assert (tmp_path / RUN).exists()
    assert (tmp_path / f"{RUN}.ctx").exists()


# OMN-28934: one total bound on the job reading of a host, largest folders first.


def _sized_runs(tmp_path: Path) -> Path:
    for name, size in (("small", 10), ("big", 30_000_000), ("mid", 3_000_000)):
        folder = tmp_path / "runs" / name
        folder.mkdir(parents=True)
        (folder / "blob").write_bytes(b"x" * size)
    return tmp_path / "runs"


def _read_bounded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    total_seconds: int,
    seconds_per_folder: float,
) -> tuple[list[str], Any]:
    runs = _sized_runs(tmp_path)
    overlay = _overlay(tmp_path)
    document = yaml.safe_load(overlay.read_text(encoding="utf-8"))
    document["reading"]["job_reading"]["total_scan_seconds"] = total_seconds
    overlay.write_text(yaml.safe_dump(document), encoding="utf-8")
    clock = [0.0]
    handler = HandlerLabDiskWatermark(
        usage=lambda _: Usage(10**12, 9 * 10**11, 10**11),
        now=lambda: NOW,
        classes=HostDiskClassReader(process_references=ProcessReferences),
        cleanup_units=lambda: (),
        ledger_rows_from=lambda _: _Rows(),
        monotonic=lambda: clock[0],
    )
    checked: list[str] = []
    real = handler.own_work

    def slow(folder: Path, *args: Any, **kwargs: Any) -> bool | None:
        checked.append(str(folder.relative_to(runs)))
        found = real(folder, *args, **kwargs)
        clock[0] += seconds_per_folder
        return found

    monkeypatch.setattr(handler, "own_work", slow)
    read = handler.handle(
        ModelLabDiskWatermarkRequest(
            host_name="host-a", overlay_file=str(overlay), dry_run=True
        )
    ).host_disk
    return checked, next(c for c in read.classes if c.class_name == "lab_run")


def test_job_reading_total_bound_reads_the_largest_first_and_counts_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked, lab_run = _read_bounded(
        tmp_path, monkeypatch, total_seconds=200, seconds_per_folder=100
    )
    # Three sized folders and the three of the overlay fixture: only the two largest fit in the bound.
    assert checked == ["big", "mid"]
    unreached = {g.package for g in lab_run.groups if g.scan_unreached}
    assert unreached == {g.package for g in lab_run.groups} - {"big", "mid"}
    assert lab_run.unread_folders == len(unreached) > 0
    assert all(g.own_work is None for g in lab_run.groups if g.scan_unreached)


def test_job_reading_inside_the_total_bound_leaves_no_folder_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked, lab_run = _read_bounded(
        tmp_path, monkeypatch, total_seconds=200, seconds_per_folder=1
    )
    assert len(checked) == len(lab_run.groups)
    assert lab_run.unread_folders == 0
    assert not any(g.scan_unreached for g in lab_run.groups)


def test_job_reading_total_bound_limits_the_time_one_git_question_may_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "folder"
    _pushed_repo(folder / "repo", tmp_path / "remotes")
    given: list[float] = []
    real = subprocess.run

    def recorded(*args: Any, **kwargs: Any) -> Any:
        given.append(kwargs["timeout"])
        return real(*args, **kwargs)

    monkeypatch.setattr(watermark_module.subprocess, "run", recorded)
    reader = _reader(_Rows(), monotonic=lambda: 0.0)
    assert reader.own_work(folder, _settings(), total_deadline=7.0) is False
    assert given
    assert max(given) <= 7.0


def test_job_reading_total_bound_an_unreached_folder_is_never_a_candidate() -> None:
    day = 86_400
    groups = tuple(
        ModelDiskGroup(
            package=name,
            revision=revision,
            copies=1,
            bytes=100,
            newest_use_age_seconds=age * day,
            held_copies=0,
            scan_unreached=unreached,
        )
        for name, unreached in (("reached", False), ("unreached", True))
        # The newest revision of a name is always kept, so each name carries an older one the age rule may take.
        for revision, age in (("old", 30), ("new", 1))
    )
    reading = ModelHostDiskHostReading(
        host_name="host-a",
        read_at=NOW,
        volumes=(
            ModelHostDiskVolume(
                path="/", total_bytes=100, free_bytes=90, used_bytes=10
            ),
        ),
        classes=(
            ModelDiskClassReading(class_name="lab_run", status="read", groups=groups),
        ),
    )
    decision = decide_host_disk(
        ModelHostDiskDecisionRequest(
            now=NOW,
            readings=(reading,),
            policy=ModelHostDiskPolicy.model_validate(
                {
                    "max_reading_age_seconds": 900,
                    "defaults": {
                        "floor_free_bytes": 1,
                        "classes": {"lab_run": {"keep_days": 7}},
                    },
                }
            ),
        )
    )
    taken = [t.package for c in decision.commands for t in c.targets]
    assert taken == ["reached"]


# OMN-28825: a folder passed over unread may borrow objects from a git store elsewhere.


def _read_borrowed(tmp_path: Path, *, passed_over: bool) -> Any:
    """``lender`` is a clone with every ref pushed and one commit no ref reaches; ``held`` may borrow it."""
    overlay = _overlay(tmp_path)
    repo = _pushed_repo(tmp_path / "runs" / "lender" / "repo", tmp_path / "remotes")
    (repo / "kept-only-here").write_text("only here", encoding="utf-8")
    _git(repo, "checkout", "-q", "-b", "side")
    _git(repo, "add", "kept-only-here")
    _git(repo, "commit", "-q", "-m", "local only")
    _git(repo, "checkout", "-q", "-")
    _git(repo, "branch", "-q", "-D", "side")
    _pushed_repo(tmp_path / "runs" / "clean" / "repo", tmp_path / "remotes-2")
    # Only the folders this test is about, so nothing else is passed over.
    for name in ("dirty", "rlane-done-0a1b2c", "rlane-open-0a1b2c"):
        shutil.rmtree(tmp_path / "runs" / name)
    held = tmp_path / "runs" / "held"
    held.mkdir()
    live = ProcessReferences(directories=[held] if passed_over else [])
    handler = HandlerLabDiskWatermark(
        usage=lambda _: Usage(10**12, 9 * 10**11, 10**11),
        now=lambda: NOW,
        classes=HostDiskClassReader(process_references=lambda: live),
        cleanup_units=lambda: (),
        ledger_rows_from=lambda _: _Rows(),
    )
    read = handler.handle(
        ModelLabDiskWatermarkRequest(
            host_name="host-a", overlay_file=str(overlay), dry_run=True
        )
    ).host_disk
    return next(c for c in read.classes if c.class_name == "lab_run")


def test_a_store_with_an_unpushed_object_is_kept_when_a_folder_was_passed_over(
    tmp_path: Path,
) -> None:
    lab_run = _read_borrowed(tmp_path, passed_over=True)
    verdicts = {g.package: g.own_work for g in lab_run.groups}
    assert verdicts["lender"] is True
    assert verdicts["clean"] is False
    assert lab_run.kept_object_stores == 1


def test_a_store_with_an_unpushed_object_is_judged_by_its_refs_when_all_was_read(
    tmp_path: Path,
) -> None:
    lab_run = _read_borrowed(tmp_path, passed_over=False)
    assert {g.package: g.own_work for g in lab_run.groups}["lender"] is False
    assert lab_run.kept_object_stores == 0
