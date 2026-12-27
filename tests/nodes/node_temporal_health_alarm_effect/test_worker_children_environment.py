# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The worker's children run from the real folder of the environment it was started with (OMN-28506)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers import lock_environment as envs
from omnimarket.nodes.node_temporal_health_alarm_effect import (
    runtime_temporal_worker as worker,
)

pytestmark = pytest.mark.unit

PRIMARY = "omnimarket.nodes.node_prove_running_workflow"


def _environment(project: Path, name: str) -> Path:
    """A real environment folder under ``.venvs``, with this interpreter and one module of its own."""
    root = project / ".venvs" / name
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(root)], check=True
    )
    (site,) = root.glob("lib/python*/site-packages")
    (site / "which_environment.py").write_text(f"NAME = {name!r}\n", encoding="utf-8")
    return root


def _link(project: Path, environment: Path) -> None:
    pending = project / ".venv.next"
    pending.symlink_to(environment.relative_to(project))
    pending.replace(project / ".venv")


def test_children_use_the_real_path_and_a_switch_changes_nothing_for_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (tmp_path / "src" / Path(*PRIMARY.split("."))).mkdir(parents=True)
    first = _environment(tmp_path, "first")
    second = _environment(tmp_path, "second")
    _link(tmp_path, first)
    monkeypatch.setenv("ONEX_TEMPORAL_WORKER_PROJECT", str(tmp_path))
    started: list[tuple[list[list[str]], dict[str, str]]] = []

    def fake_supervise(
        commands: list[list[str]], environ: dict[str, str], **_k: object
    ) -> int:
        started.append((commands, environ))
        return 0

    monkeypatch.setattr(worker, "supervise", fake_supervise)
    monkeypatch.setattr(worker, "revision_watch", lambda *_a, **_k: None)
    monkeypatch.setattr(worker, "unconfigured_reporter", lambda *_a, **_k: None)

    assert (
        worker.main(["--queues", "onex-prove-running", "--omni-home", str(tmp_path)])
        == 0
    )
    capsys.readouterr()

    ((commands, environ),) = started
    (command,) = commands
    assert command[:3] == [str(first.resolve() / "bin" / "python"), "-m", PRIMARY]
    assert "uv" not in command
    assert environ["VIRTUAL_ENV"] == str(first.resolve())
    assert environ["PATH"].startswith(str(first.resolve() / "bin"))

    _link(tmp_path, second)
    seen = subprocess.run(
        [command[0], "-c", "import which_environment as w; print(w.NAME)"],
        env=environ,
        capture_output=True,
        text=True,
        check=True,
    )
    assert seen.stdout.strip() == "first"


def test_a_checkout_with_no_environment_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="has no environment"):
        worker.environment_root(tmp_path)


UV = shutil.which("uv") or "uv"


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
        check=False,
    )


def _lock(project: Path, version: str, body: str = "") -> None:
    """An installable project named like the real one, locked; a new version is a moved lock."""
    package = project / "src" / Path(*PRIMARY.split("."))
    package.mkdir(parents=True, exist_ok=True)
    for folder in (package, package.parent, package.parent.parent):
        (folder / "__init__.py").write_text("", encoding="utf-8")
    (package / "__init__.py").write_text(body, encoding="utf-8")
    # the unit's own module and its worker block, as the real checkout carries them: they name the programs checked
    unit = package.parent / "node_temporal_health_alarm_effect"
    unit.mkdir(exist_ok=True)
    (unit / "__init__.py").write_text("", encoding="utf-8")
    (unit / "runtime_temporal_worker.py").write_text("", encoding="utf-8")
    (unit / "contract.yaml").write_text(
        f"worker:\n  module: {PRIMARY}\n", encoding="utf-8"
    )
    (project / "pyproject.toml").write_text(
        f'[project]\nname = "omnimarket"\nversion = "{version}"\n'
        'requires-python = ">=3.12"\n[build-system]\n'
        'requires = ["uv_build"]\nbuild-backend = "uv_build"\n',
        encoding="utf-8",
    )
    done = _run([UV, "lock", "--python", sys.executable, "--project", str(project)])
    assert done.returncode == 0, done.stderr


def _start_after_a_moved_lock(
    project: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> tuple[Path, list[str]]:
    """Build the first environment, move the lock, start the worker with no installer in between."""
    for name in list(os.environ):
        if name.startswith("UV_") and name != "UV_CACHE_DIR":
            monkeypatch.delenv(name)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("UV_OFFLINE", "1")
    _lock(project, "1")
    first = envs.ensure_environment(
        _run,
        UV,
        str(getattr(sys, "_base_executable", sys.executable)),
        project,
        programs=(PRIMARY,),
        processes=lambda: [],
    )
    assert first.path is not None, first.cause
    _lock(project, "2", body)
    monkeypatch.setenv("ONEX_TEMPORAL_WORKER_PROJECT", str(project))
    started: list[list[str]] = []

    def fake_supervise(commands: list[list[str]], *_a: object, **_k: object) -> int:
        started.extend(commands)
        return 0

    monkeypatch.setattr(worker, "supervise", fake_supervise)
    monkeypatch.setattr(worker, "revision_watch", lambda *_a, **_k: None)
    monkeypatch.setattr(worker, "unconfigured_reporter", lambda *_a, **_k: None)
    assert worker.main(["--queues", "onex-prove-running"]) == 0
    (command,) = started
    return first.path.resolve(), command


def test_a_moved_lock_is_built_and_switched_before_the_children_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    former, command = _start_after_a_moved_lock(tmp_path / "p", monkeypatch, "")
    present = (tmp_path / "p" / ".venv").resolve()
    assert present != former, capsys.readouterr().out
    assert command[0] == str(present / "bin" / "python")
    assert former.is_dir()


def test_a_failed_build_at_start_keeps_the_former_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    former, command = _start_after_a_moved_lock(
        tmp_path / "p", monkeypatch, "raise RuntimeError('broken revision')\n"
    )
    assert (tmp_path / "p" / ".venv").resolve() == former
    assert command[0] == str(former / "bin" / "python")
    assert "broken revision" in capsys.readouterr().out


def test_a_move_of_the_lock_alone_ends_the_children_so_they_restart_on_it(
    tmp_path: Path,
) -> None:
    project = tmp_path / "p"
    (project / "src").mkdir(parents=True)
    (project / "uv.lock").write_text("a\n", encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    git = ["git", "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@e.com"]
    for step in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "one"]):
        subprocess.run(
            [*git, *step], env=scrub_git_location_env(os.environ), check=True
        )
    watch = worker.revision_watch(
        worker.HandlerTemporalWorkerRevision(),
        project,
        [PRIMARY],
        poll_s=1.0,
        git_timeout_s=30.0,
    )
    assert watch.changed() == []
    (project / "uv.lock").write_text("b\n", encoding="utf-8")
    for step in (["add", "-A"], ["commit", "-q", "-m", "two"]):
        subprocess.run(
            [*git, *step], env=scrub_git_location_env(os.environ), check=True
        )
    assert watch.changed() == ["uv.lock"]
