# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One read-only environment per lock revision, and ``.venv`` only a link to it (OMN-28506).

The builds here are real ``uv`` builds of a project with no dependency, offline.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers import lock_environment as envs

pytestmark = pytest.mark.unit

UV = shutil.which("uv") or "uv"


def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    # A caller's UV_NO_SYNC or UV_PROJECT_ENVIRONMENT would change what ``uv run`` does here.
    environ = {
        name: value
        for name, value in scrub_git_location_env(os.environ).items()
        if name != "VIRTUAL_ENV"
        and (not name.startswith("UV_") or name == "UV_CACHE_DIR")
    }
    environ["UV_OFFLINE"] = "1"
    return subprocess.run(
        argv, capture_output=True, text=True, env=environ, check=False
    )


def write_project(root: Path, version: str) -> Path:
    """A project with no dependency and no build, and its lock; a new version is a moved lock."""
    root.mkdir(exist_ok=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "sample"\nversion = "{version}"\n'
        'requires-python = ">=3.12"\ndependencies = []\n',
        encoding="utf-8",
    )
    done = run([UV, "lock", "--python", sys.executable, "--project", str(root)])
    assert done.returncode == 0, done.stderr
    return root


def ensure(project: Path, *, programs: tuple[str, ...] = ("json",), texts=None):
    return envs.ensure_environment(
        run,
        UV,
        sys.executable,
        project,
        programs=programs,
        processes=texts or (lambda: []),
    )


def snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): os.readlink(path)
        if path.is_symlink()
        else hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_symlink() or path.is_file()
    }


def plant_live_folder(project: Path) -> Path:
    live = project / ".venv"
    (live / "bin").mkdir(parents=True)
    (live / "marker").write_text("live", encoding="utf-8")
    return live


@pytest.mark.parametrize("missing", ["METADATA", "RECORD"])
def test_build_refuses_damage_in_an_install_record(
    tmp_path: Path, missing: str
) -> None:
    project = write_project(tmp_path / "p", "1")
    live = plant_live_folder(project)
    before = snapshot(live)

    def damaged(argv: list[str]) -> subprocess.CompletedProcess[str]:
        done = run(argv)
        if "sync" in argv:
            target = Path(argv[1].split("=", 1)[1])
            (site,) = target.glob("lib/python*/site-packages")
            record = site / "broken-1.0.dist-info"
            record.mkdir()
            for name in {"METADATA", "RECORD"} - {missing}:
                (record / name).write_text("", encoding="utf-8")
        return done

    result = envs.ensure_environment(
        damaged, UV, sys.executable, project, programs=(), processes=lambda: []
    )
    assert result.path is None
    assert f"broken-1.0.dist-info lacks {missing}" in result.cause
    assert not live.is_symlink()
    assert snapshot(live) == before
    assert [p for p in (project / ".venvs").iterdir() if p.is_dir()] == []


def test_build_refuses_damage_when_a_program_does_not_import(tmp_path: Path) -> None:
    project = write_project(tmp_path / "p", "1")
    live = plant_live_folder(project)
    result = ensure(project, programs=("json", "no_such_program"))
    assert result.path is None
    assert "no_such_program: ModuleNotFoundError" in result.cause
    assert not live.is_symlink()
    assert (live / "marker").is_file()


def test_build_refuses_damage_never_copies_the_live_environment(
    tmp_path: Path,
) -> None:
    project = write_project(tmp_path / "p", "1")
    record = plant_live_folder(project) / "lib/python3.12/site-packages/bad.dist-info"
    record.mkdir(parents=True)
    result = ensure(project)
    assert result.cause == ""
    wanted = envs.environment_fingerprint(project, sys.executable)
    assert result.path == project / ".venvs" / str(wanted)
    assert list(result.path.rglob("bad.dist-info")) == []
    assert (project / ".venv").resolve() == result.path.resolve()


def test_switch_never_absent_during_a_hundred_switches(tmp_path: Path) -> None:
    project = tmp_path
    plant_live_folder(project)
    targets = []
    for name in ("one", "two"):
        target = project / ".venvs" / name
        target.mkdir(parents=True)
        (target / "marker").write_text(name, encoding="utf-8")
        targets.append(target)
    missing: list[str] = []
    reads = [0]
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            try:
                os.close(os.open(project / ".venv" / "marker", os.O_RDONLY))
                reads[0] += 1
            except OSError as error:
                missing.append(repr(error))

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        for index in range(100):
            envs.switch(project, targets[index % 2])
    finally:
        stop.set()
        thread.join()
    assert missing == []
    assert reads[0] > 0
    assert (project / ".venv").is_symlink()
    assert (project / ".venv").resolve() == targets[1].resolve()


def test_finished_environment_refuses_writes_after_the_lock_moved(
    tmp_path: Path,
) -> None:
    project = write_project(tmp_path / "p", "1")
    built = ensure(project)
    assert built.path is not None, built.cause
    # a build backend makes the project a package, so a moved lock asks for an install into the environment
    package = project / "src" / "sample"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    dependency = tmp_path / "extra"
    (dependency / "extra").mkdir(parents=True)
    (dependency / "extra" / "__init__.py").write_text("", encoding="utf-8")
    (dependency / "pyproject.toml").write_text(
        '[project]\nname = "extra"\nversion = "1"\n[build-system]\n'
        'requires = ["uv_build"]\nbuild-backend = "uv_build"\n'
        "[tool.uv.build-backend]\nmodule-root = ''\n",
        encoding="utf-8",
    )
    with (project / "pyproject.toml").open("a", encoding="utf-8") as stream:
        stream.write('[tool.uv.sources]\nextra = { path = "../extra" }\n')
    text = (project / "pyproject.toml").read_text(encoding="utf-8")
    (project / "pyproject.toml").write_text(
        text.replace("dependencies = []", 'dependencies = ["extra"]'),
        encoding="utf-8",
    )
    locked = run([UV, "lock", "--python", sys.executable, "--project", str(project)])
    assert locked.returncode == 0, locked.stderr
    before = snapshot(built.path)

    for argv in (
        [UV, "run", "--frozen", "--project", str(project), "python", "-c", "pass"],
        [UV, "sync", "--frozen", "--project", str(project)],
    ):
        done = run(argv)
        assert done.returncode != 0, f"{argv[1]} wrote: {done.stderr}"
        assert "ermission denied" in done.stderr
        assert snapshot(built.path) == before

    still = run([str(project / ".venv" / "bin" / "python"), "-c", "print('runs')"])
    assert still.stdout.strip() == "runs"


def _three_revisions(project: Path, texts) -> list[Path]:
    built = []
    for version in ("1", "2", "3"):
        write_project(project, version)
        result = ensure(project, texts=texts)
        assert result.path is not None, result.cause
        built.append(result.path)
    return built


def test_old_environment_kept_while_used_by_a_process(tmp_path: Path) -> None:
    project = tmp_path / "p"
    named: list[bytes] = []
    first, second, third = _three_revisions(project, lambda: list(named))
    # nothing named the first one when the third was built
    assert not first.exists()
    assert second.exists()
    assert third.exists()

    named.append(os.fsencode(f"{second}/bin/python"))
    write_project(project, "4")
    fourth = ensure(project, texts=lambda: list(named))
    assert second.exists(), "a running process names it"
    assert third.exists(), "the one before the present"

    named.clear()
    ensure(project, texts=lambda: list(named))
    assert not second.exists()
    assert third.exists()
    assert fourth.path is not None
    assert fourth.path.exists()


def test_old_environment_kept_while_used_cannot_be_read(tmp_path: Path) -> None:
    def unreadable() -> list[bytes]:
        raise OSError("no process list")

    project = tmp_path / "p"
    built = _three_revisions(project, unreadable)
    assert all(path.exists() for path in built)


def test_old_environment_kept_while_used_when_the_lock_goes_back_and_its_check_fails(
    tmp_path: Path,
) -> None:
    project = write_project(tmp_path / "p", "1")
    first = ensure(project)
    assert first.path is not None, first.cause
    write_project(project, "2")
    second = ensure(project)
    assert second.path is not None, second.cause
    before = snapshot(first.path)
    write_project(project, "1")

    result = ensure(project, programs=("no_such_program",))

    assert result.path is None
    assert "no_such_program" in result.cause
    assert first.path.is_dir(), "the one before the present was removed"
    assert snapshot(first.path) == before
    assert (project / ".venv").resolve() == second.path.resolve()


def test_finished_environment_refuses_writes_when_the_build_stopped_before_sealing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p", "1")

    def stopped(_environment: Path) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(envs, "make_read_only", stopped)
        with pytest.raises(KeyboardInterrupt):
            ensure(project)

    built = ensure(project)

    assert built.path is not None, built.cause
    assert built.path.stat().st_mode & 0o222 == 0
    assert (built.path / "pyvenv.cfg").stat().st_mode & 0o222 == 0


def test_a_link_is_ignored_where_the_checkout_only_ignores_a_folder(
    tmp_path: Path,
) -> None:
    project = write_project(tmp_path / "p", "1")
    (project / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    subprocess.run(
        ["git", "init", "-q", str(project)],
        env=scrub_git_location_env(os.environ),
        check=True,
    )
    result = ensure(project)
    assert result.path is not None, result.cause
    status = subprocess.run(
        ["git", "-C", str(project), "status", "--porcelain", "-uall"],
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
        check=True,
    )
    assert ".venv" not in status.stdout, status.stdout
