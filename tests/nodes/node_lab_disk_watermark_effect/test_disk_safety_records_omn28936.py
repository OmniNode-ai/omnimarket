# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Unsaved work stays, and an ended job's plain context files are copied before its run folder goes (OMN-28936).

Real folders and real git repositories under ``tmp_path``; the ledger and the process list are faked.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.model_host_disk_orchestrator import (
    ModelHostDiskEvictCompleted,
    ModelHostDiskEvictFailed,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict import (
    HandlerHostDiskEvict,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_classes import (
    HostDiskClassReader,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelHostDiskEvictInput,
    ModelJobReadingSettings,
    ModelJobRecordSettings,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_lab_disk_watermark_effect.test_temp_retention_by_fill_jobs_omn28167 import (
    NOW,
    _command,
    _git,
    _pushed_repo,
    _reader,
    _request,
    _Rows,
    _settings,
    _wired,
)

RUN = "rlane-lane-a-0a1b2c"
CTX = f"{RUN}.ctx"
# The fake ledger's TERMINAL rows are stamped eleven hours before NOW.
AFTER_A_DAY = NOW + timedelta(hours=14)


def _record_settings(records: Path, **changes: Any) -> ModelJobReadingSettings:
    values: dict[str, Any] = {
        "folder": str(records),
        "min_ended_hours": 24,
        "held_name_patterns": (r".*\.(pem|key|sqlite|db|dump)", r".*(login|restore).*"),
    }
    return _settings(records=ModelJobRecordSettings(**(values | changes)))


def _layout(tmp_path: Path) -> tuple[Path, Path]:
    """A run folder holding a pushed clone, and its context folder holding plain files."""
    runs = tmp_path / "runs"
    _pushed_repo(runs / RUN / "repo", tmp_path / "remotes")
    (runs / CTX / "ledger").mkdir(parents=True)
    (runs / CTX / "run.out").write_text("the job said this", encoding="utf-8")
    (runs / CTX / "ledger" / "rows.md").write_text("row", encoding="utf-8")
    return runs, tmp_path / "records"


def _run(
    runs: Path,
    settings: ModelJobReadingSettings,
    *,
    now: Any = AFTER_A_DAY,
    practice: bool = False,
) -> Any:
    reader = _reader(
        _Rows(terminal=("lane-a",)),
        now=lambda: now,
        classes=HostDiskClassReader(process_references=lambda: ProcessReferences()),
    )
    handler: HandlerHostDiskEvict = _wired(reader)
    return handler.handle(
        ModelHostDiskEvictInput(
            evict=_request(_command(RUN, CTX), practice=practice),
            host_name="host-a",
            roots={"lab_run": str(runs)},
            job_reading=settings,
        )
    )


def test_a_planted_unpushed_commit_keeps_the_run_folder_and_its_context(
    tmp_path: Path,
) -> None:
    runs, records = _layout(tmp_path)
    repo = runs / RUN / "repo"
    (repo / "a").write_text("b", encoding="utf-8")
    _git(repo, "commit", "-qam", "not pushed")
    result = _run(runs, _record_settings(records))
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert result.evicted_count == 0
    assert (repo / "a").exists()
    assert (runs / CTX / "run.out").exists()
    assert f"{RUN}: kept, own work" in result.detail


def test_an_ended_jobs_context_files_are_copied_and_then_the_run_folder_goes(
    tmp_path: Path,
) -> None:
    runs, records = _layout(tmp_path)
    result = _run(runs, _record_settings(records))
    assert isinstance(result, ModelHostDiskEvictCompleted)
    assert result.evicted_count == 2
    assert not (runs / RUN).exists()
    assert not (runs / CTX).exists()
    copied = records / "host-a" / CTX
    assert (copied / "run.out").read_text(encoding="utf-8") == "the job said this"
    assert (copied / "ledger" / "rows.md").read_text(encoding="utf-8") == "row"


def test_a_job_ended_less_than_a_day_ago_keeps_its_context(tmp_path: Path) -> None:
    runs, records = _layout(tmp_path)
    result = _run(runs, _record_settings(records), now=NOW)
    assert result.evicted_count == 0
    assert (runs / CTX / "run.out").exists()
    assert (runs / RUN).exists()
    assert not records.exists()


def test_without_record_settings_a_context_with_files_is_kept(tmp_path: Path) -> None:
    runs, _ = _layout(tmp_path)
    result = _run(runs, _settings())
    assert result.evicted_count == 0
    assert (runs / CTX / "run.out").exists()


def test_practice_mode_copies_nothing_and_removes_nothing(tmp_path: Path) -> None:
    runs, records = _layout(tmp_path)
    result = _run(runs, _record_settings(records), practice=True)
    assert result.evicted_count == 2
    assert (runs / RUN).exists()
    assert (runs / CTX / "run.out").exists()
    assert not records.exists()


@pytest.mark.parametrize("planted", ["id.pem", "state.sqlite", "restore-notes", "link"])
def test_a_held_name_or_a_link_in_the_context_keeps_the_unit(
    tmp_path: Path, planted: str
) -> None:
    runs, records = _layout(tmp_path)
    if planted == "link":
        (runs / CTX / planted).symlink_to(tmp_path)
    else:
        (runs / CTX / planted).write_text("x", encoding="utf-8")
    result = _run(runs, _record_settings(records))
    assert result.evicted_count == 0
    assert (runs / RUN).exists()
    assert (runs / CTX / "run.out").exists()


def test_a_repository_with_unpushed_work_in_the_context_keeps_the_unit(
    tmp_path: Path,
) -> None:
    runs, records = _layout(tmp_path)
    repo = _pushed_repo(runs / CTX / "repo", tmp_path / "remotes")
    (repo / "a").write_text("b", encoding="utf-8")
    _git(repo, "commit", "-qam", "not pushed")
    result = _run(runs, _record_settings(records))
    assert result.evicted_count == 0
    assert (repo / "a").exists()


def test_a_record_that_cannot_be_written_removes_nothing(tmp_path: Path) -> None:
    runs, records = _layout(tmp_path)
    records.write_text("a file where the records folder should be", encoding="utf-8")
    result = _run(runs, _record_settings(records))
    assert isinstance(result, ModelHostDiskEvictCompleted | ModelHostDiskEvictFailed)
    assert (runs / RUN).exists()
    assert (runs / CTX / "run.out").exists()
    assert "records not copied" in result.detail


def test_a_records_folder_inside_the_removal_root_removes_nothing(
    tmp_path: Path,
) -> None:
    runs, _ = _layout(tmp_path)
    result = _run(runs, _record_settings(runs / CTX / "records"))
    assert (runs / CTX / "run.out").exists()
    assert (runs / RUN).exists()
    assert "records not copied" in result.detail


def test_an_earlier_record_is_never_overwritten(tmp_path: Path) -> None:
    runs, records = _layout(tmp_path)
    earlier = records / "host-a" / CTX / "run.out"
    earlier.parent.mkdir(parents=True)
    earlier.write_text("an earlier copy", encoding="utf-8")
    result = _run(runs, _record_settings(records))
    assert result.evicted_count == 2
    assert earlier.read_text(encoding="utf-8") == "an earlier copy"
    texts = {p.read_text(encoding="utf-8") for p in earlier.parent.glob("run.out*")}
    assert "the job said this" in texts


def test_the_reading_lets_the_decision_take_a_due_context(tmp_path: Path) -> None:
    runs, records = _layout(tmp_path)
    settings = _record_settings(records)
    names = (RUN, CTX)
    due = _reader(_Rows(terminal=("lane-a",)), now=lambda: AFTER_A_DAY).own_works(
        runs, names, settings
    )
    assert due == {RUN: False, CTX: False}
    early = _reader(_Rows(terminal=("lane-a",)), now=lambda: NOW).own_works(
        runs, names, settings
    )
    assert early == {RUN: False, CTX: None}


def test_files_beside_a_pushed_repository_in_the_context_are_never_lost_uncopied(
    tmp_path: Path,
) -> None:
    runs, records = _layout(tmp_path)
    _pushed_repo(runs / CTX / "repo", tmp_path / "remotes")
    settings = _record_settings(records)
    works = _reader(_Rows(terminal=("lane-a",)), now=lambda: AFTER_A_DAY).own_works(
        runs, (CTX,), settings
    )
    assert works == {CTX: None}
    result = _run(runs, settings)
    assert result.evicted_count == 0
    assert (runs / CTX / "run.out").exists()
