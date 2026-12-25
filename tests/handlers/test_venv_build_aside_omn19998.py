# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A project venv is rebuilt beside the live one and swapped in, so no reader sees a half-written package (OMN-19998).

``uv run --frozen --project <clone>`` and ``uv sync`` rewrite ``<clone>/.venv`` in place: a package is uninstalled and
then installed again, and a reader that imports in between fails with ModuleNotFoundError (the omnibase_core enums
read at the top of the hour). The rebuild now happens in a sibling directory and one exchange makes it live.
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

import pytest

from omnimarket.handlers.venv_build_aside import (
    FINGERPRINT_FILE,
    fingerprint,
    refresh_aside,
)

pytestmark = pytest.mark.unit

MODULE = Path("lib/python3.12/site-packages/omnibase_core/enums/enum_color_scheme.py")


def make_project(root: Path, lock: str = "lock-a") -> Path:
    project = root / "clone"
    venv = project / ".venv"
    (venv / MODULE).parent.mkdir(parents=True)
    (venv / MODULE).write_text("OLD", encoding="utf-8")
    (venv / "bin").mkdir()
    (venv / "bin" / "onex").write_text(
        f"#!{venv}/bin/python\nprint('x')\n", encoding="utf-8"
    )
    (project / "uv.lock").write_text(lock, encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    return project


class SyncRecorder:
    """Plays ``env UV_PROJECT_ENVIRONMENT=<dir> uv sync ...``: reinstalls a module the way uv does (remove, then write)."""

    def __init__(self, returncode: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.returncode = returncode

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        target = Path(
            next(
                word.split("=", 1)[1]
                for word in argv
                if word.startswith("UV_PROJECT_ENVIRONMENT=")
            )
        )
        if self.returncode:
            (target / MODULE).unlink()  # a failed install leaves the module gone
            return subprocess.CompletedProcess(argv, self.returncode, "", "boom")
        (target / MODULE).unlink()
        (target / MODULE).write_text("NEW", encoding="utf-8")
        (target / "bin" / "onex").write_text(
            f"#!{target}/bin/python\nprint('x')\n", encoding="utf-8"
        )
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_golden_a_reader_loop_never_sees_the_module_missing(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    live = project / ".venv" / MODULE
    seen: set[str] = set()
    failures: list[str] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            try:
                seen.add(live.read_text(encoding="utf-8"))
            except OSError as exc:
                failures.append(repr(exc))

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        outcome = refresh_aside(SyncRecorder(), "uv", "python3.12", project)
    finally:
        stop.set()
        thread.join()
    assert outcome is None
    assert failures == []
    assert live.read_text(encoding="utf-8") == "NEW"
    assert seen <= {"OLD", "NEW"}


def test_the_positive_control_an_in_place_reinstall_is_seen_by_the_reader(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    live = project / ".venv" / MODULE
    live.unlink()  # what uv does between uninstall and install
    with pytest.raises(FileNotFoundError):
        live.read_text(encoding="utf-8")


def test_the_sync_runs_in_a_sibling_directory_never_the_live_venv(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    recorder = SyncRecorder()
    assert refresh_aside(recorder, "uv", "python3.12", project) is None
    (call,) = recorder.calls
    target = next(
        word.split("=", 1)[1]
        for word in call
        if word.startswith("UV_PROJECT_ENVIRONMENT=")
    )
    assert Path(target) != project / ".venv"
    assert Path(target).parent == project
    assert "--frozen" in call
    assert "--inexact" in call
    assert not Path(target).exists(), "the old venv is removed after the swap"


def test_the_swapped_in_venv_names_the_live_path_in_its_scripts(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    refresh_aside(SyncRecorder(), "uv", "python3.12", project)
    script = (project / ".venv" / "bin" / "onex").read_text(encoding="utf-8")
    assert script.startswith(f"#!{project / '.venv'}/bin/python")


def test_a_venv_that_matches_the_lock_is_not_rebuilt(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    (project / ".venv" / FINGERPRINT_FILE).write_text(
        fingerprint(project, "python3.12") or "", encoding="utf-8"
    )
    recorder = SyncRecorder()
    assert refresh_aside(recorder, "uv", "python3.12", project) is None
    assert recorder.calls == []


def test_a_moved_lock_is_rebuilt_and_the_new_fingerprint_is_recorded(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    refresh_aside(SyncRecorder(), "uv", "python3.12", project)
    first = (project / ".venv" / FINGERPRINT_FILE).read_text(encoding="utf-8")
    (project / "uv.lock").write_text("lock-b", encoding="utf-8")
    recorder = SyncRecorder()
    refresh_aside(recorder, "uv", "python3.12", project)
    assert len(recorder.calls) == 1
    assert (project / ".venv" / FINGERPRINT_FILE).read_text(encoding="utf-8") != first


def test_error_a_failed_sync_leaves_the_live_venv_untouched(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    outcome = refresh_aside(SyncRecorder(returncode=2), "uv", "python3.12", project)
    assert outcome is not None
    assert outcome.returncode == 2
    assert (project / ".venv" / MODULE).read_text(encoding="utf-8") == "OLD"
    assert [p.name for p in project.iterdir() if p.name.startswith(".venv.")] == []


def test_a_project_with_no_lock_has_no_fingerprint_and_is_left_alone(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    (project / "uv.lock").unlink()
    assert fingerprint(project, "python3.12") is None
    recorder = SyncRecorder()
    assert refresh_aside(recorder, "uv", "python3.12", project) is None
    assert recorder.calls == []
