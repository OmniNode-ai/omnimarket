# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""start_look changes_nothing: the same jobs with and without the look, and with every fault inside it."""

from __future__ import annotations

import errno
import hashlib
import importlib.abc
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from importlib.machinery import ModuleSpec
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    handler_start_look as look_module,
)

from .start_look_pass import ON, Pass

pytestmark = pytest.mark.unit

MODULE = look_module.__name__

#: The time limit of the whole child process, its imports included.
PASS_MUST_END_SECONDS = 120


def without_look(monkeypatch: pytest.MonkeyPatch, root: Path) -> dict[str, Any]:
    with monkeypatch.context() as patch:
        patch.setattr(fill, "start_look", lambda *_: None)
        return Pass(patch, root).seen()


def _os(**over: Any) -> SimpleNamespace:
    names = (
        "open",
        "fstat",
        "write",
        "close",
        "O_WRONLY",
        "O_APPEND",
        "O_CREAT",
        "O_NONBLOCK",
    )
    return SimpleNamespace(**{**{name: getattr(os, name) for name in names}, **over})


class _CrashAtImport(importlib.abc.MetaPathFinder):
    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: object = None
    ) -> ModuleSpec | None:
        if fullname == MODULE:
            raise RuntimeError("crash at import")
        return None


def full_disk(patch: pytest.MonkeyPatch, release: Event) -> None:
    def write(*_: object) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    patch.setattr(look_module, "os", _os(write=write))


def hanging_write(patch: pytest.MonkeyPatch, release: Event) -> None:
    patch.setattr(look_module, "os", _os(write=lambda *_: release.wait(60) and 0))


def slow_judging(patch: pytest.MonkeyPatch, release: Event) -> None:
    patch.setattr(
        look_module.HandlerStartLook, "handle", lambda *_: release.wait(60) and None
    )


def crash_judging(patch: pytest.MonkeyPatch, release: Event) -> None:
    def crash(*_: object) -> None:
        raise RuntimeError("crash while judging")

    patch.setattr(look_module.HandlerStartLook, "handle", crash)


def crash_handing_over(patch: pytest.MonkeyPatch, release: Event) -> None:
    def crash(*_: object) -> None:
        raise RuntimeError("crash in the call itself")

    patch.setattr(look_module.StartLookRun, "seen", crash)
    patch.setattr(look_module.StartLookRun, "attempt", crash)


def crash_at_import(patch: pytest.MonkeyPatch, release: Event) -> None:
    patch.delitem(sys.modules, MODULE)
    patch.setattr(sys, "meta_path", [_CrashAtImport(), *sys.meta_path])


def missing_module(patch: pytest.MonkeyPatch, release: Event) -> None:
    patch.setitem(sys.modules, MODULE, None)


FAULTS = {
    "none": None,
    "full-disk": full_disk,
    "hanging-write": hanging_write,
    "slow-judging": slow_judging,
    "crash-judging": crash_judging,
    "crash-handing-over": crash_handing_over,
    "crash-at-import": crash_at_import,
    "missing-module": missing_module,
}
#: The faults that leave the pass a working look: each start must still have its row.
WITH_ROWS = {"none"}


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_start_look_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str
) -> None:
    root = tmp_path / "root"
    expected = without_look(monkeypatch, root)
    assert [
        send["argv"][send["argv"].index("--lane") + 1] for send in expected["sends"]
    ] == [
        "q-a",
        "q-b",
        "q-c",
    ]
    release = Event()
    try:
        with monkeypatch.context() as patch:
            run = Pass(patch, root)
            if (inject := FAULTS[fault]) is not None:
                inject(patch, release)
            assert run.seen() == expected
            if fault not in ("hanging-write", "slow-judging"):
                assert len(run.row_lines()) == (3 if fault in WITH_ROWS else 0)
    finally:
        release.set()


@pytest.mark.parametrize(
    "setting",
    [None, {**ON, "enabled": False}, {"enabled": True}],
    ids=["no-record", "disabled", "half-a-record"],
)
def test_start_look_changes_nothing_while_it_is_off_and_says_so_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    setting: dict[str, object] | None,
) -> None:
    root = tmp_path / "root"
    expected = without_look(monkeypatch, root)
    capsys.readouterr()
    with monkeypatch.context() as patch:
        run = Pass(patch, root, setting=setting)
        assert run.seen() == expected
        assert run.row_lines() == []
    assert capsys.readouterr().err.count("START-LOOK off") == 1


def test_start_look_changes_nothing_on_a_repeated_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The step run again over the same plan, and the same text handed over twice."""
    root = tmp_path / "root"
    with monkeypatch.context() as patch:
        patch.setattr(fill, "start_look", lambda *_: None)
        plain = Pass(patch, root)
        expected = [plain.seen(), plain.seen()]
    with monkeypatch.context() as patch:
        run = Pass(patch, root)
        assert [run.seen(), run.seen()] == expected
        assert len(run.row_lines()) == 3
        look = run.looks[0]
        task = Path(run.config["task_dir"]) / "task-q-a.txt"
        look.seen(SimpleNamespace(lane="q-a", ticket="OMN-1", pr="-", brief="x"), task)
        assert len(run.row_lines()) == 3


def test_start_look_changes_nothing_when_the_text_changes_after_the_look(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "root"
    expected = without_look(monkeypatch, root)
    with monkeypatch.context() as patch:
        run = Pass(patch, root)
        assert run.seen() == expected
        task = Path(run.config["task_dir"]) / "task-q-a.txt"
        before = task.read_bytes()
        task.write_bytes(before + b"added after the look\n")
        rows = run.row_lines()
    assert hashlib.sha256(before).hexdigest() in rows[0]
    assert len(rows) == 3


def test_start_look_changes_nothing_when_a_look_never_returns_and_the_pass_still_ends(
    tmp_path: Path,
) -> None:
    try:
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.nodes.node_lab_fill_temporal_effect.start_look_pass",
                str(tmp_path / "root"),
            ],
            cwd=Path(__file__).parents[3],
            capture_output=True,
            text=True,
            timeout=PASS_MUST_END_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(
            f"pass did not end within {PASS_MUST_END_SECONDS} seconds "
            "when a look never returns"
        )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.splitlines()[-1]) == ["q-a", "q-b", "q-c"]


def test_start_look_changes_nothing_with_a_late_writer_from_the_pass_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A look still running when the next pass starts on the same folder writes its row as that folder goes."""
    root = tmp_path / "root"
    removing, written = Event(), Event()
    handle = look_module.HandlerStartLook.handle
    append = look_module.StartLookRun._append
    rmdir = os.rmdir

    def late_handle(self: Any, request: Any) -> Any:
        removing.wait(1)
        return handle(self, request)

    def noted_append(self: Any, row: Any, limit: int) -> None:
        append(self, row, limit)
        written.set()

    def held_rmdir(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path).name == "lane-queue":
            removing.set()
            written.wait(10)
        rmdir(path, *args, **kwargs)

    monkeypatch.setattr(look_module.HandlerStartLook, "handle", late_handle)
    monkeypatch.setattr(look_module.StartLookRun, "_append", noted_append)
    first = Pass(monkeypatch, root)
    first.seen()
    with monkeypatch.context() as patch:
        patch.setattr(os, "rmdir", held_rmdir)
        Pass(patch, root)
    assert written.is_set()
    assert not (Path(first.config["task_dir"]) / "start-look.jsonl").exists()


def test_start_look_changes_nothing_in_the_placers_time_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "root"
    run = Pass(monkeypatch, root)
    run.seen()
    expected = [int(run.config["place_timeout_seconds"])] * 3
    assert [send["limit"] for send in run.sends] == expected, (
        "placer time limit changed with the look"
    )
    plain = without_look(monkeypatch, root)
    assert [send["limit"] for send in plain["sends"]] == expected, (
        "placer time limit differs without the look"
    )
