# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The installer's start check never syncs a project's venv in place (OMN-19998).

The check ran ``uv run --frozen --project <clone> python -m <module> --help``, and ``uv run`` syncs ``<clone>/.venv`` in
place: omnibase_core was uninstalled and installed again while the alarm ticks and the integration publish imported it
(ModuleNotFoundError on omnibase_core.enums.enum_color_scheme). The venv is now rebuilt beside the live one and swapped in,
and the probe then runs with ``--no-sync``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsResult,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    BREW_PYTHON,
    _run,
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def mac_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are of the launchd job, and the unit they use also declares a Linux timer (OMN-26662)."""
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.host_platform",
        lambda: "darwin",
    )


@pytest.fixture(autouse=True)
def brew_python_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path == BREW_PYTHON,
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def locked_checkout(path: Path) -> str:
    make_checkout(path)
    (path / ".gitignore").write_text(".venv\n", encoding="utf-8")
    (path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    _run(["git", "-C", str(path), "add", "-A"], check=True)
    _run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@e.com",
            "commit",
            "-q",
            "-m",
            "lock",
        ],
        check=True,
    )
    return _run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class Venvs:
    """git and id run for real; a uv sync into UV_PROJECT_ENVIRONMENT writes a venv there; everything else succeeds."""

    def __init__(self, sync_returncode: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.sync_returncode = sync_returncode

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] in ("git", "id"):
            return _run(argv, capture_output=True, text=True, check=False)
        self.calls.append(argv)
        target = next(
            (
                w.split("=", 1)[1]
                for w in argv
                if w.startswith("UV_PROJECT_ENVIRONMENT=")
            ),
            None,
        )
        if target and "sync" in argv:
            if self.sync_returncode:
                return subprocess.CompletedProcess(argv, self.sync_returncode, "", "no")
            (Path(target) / "bin").mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def uv_calls(self) -> list[list[str]]:
        return [c for c in self.calls if "/usr/bin/uv" in c]


def install(
    tmp_path: Path, run: Venvs, revision: str, branch: Path
) -> ModelRegistryUnitsResult:
    return HandlerRegistryUnits(run).handle(
        request(
            tmp_path,
            mode="install",
            project_path=str(branch),
            expected_revision=revision,
        )
    )


def test_golden_no_uv_call_syncs_the_live_venv_and_the_probe_does_not_sync(
    tmp_path: Path,
) -> None:
    branch = tmp_path / "branch"
    revision = locked_checkout(branch)
    run = Venvs()
    result = install(tmp_path, run, revision, branch)
    assert result.status == "success", result.stderr
    syncs = [c for c in run.uv_calls() if "sync" in c]
    assert len(syncs) == 1
    assert f"UV_PROJECT_ENVIRONMENT={branch / '.venv'}" not in syncs[0]
    probe = next(c for c in run.uv_calls() if "run" in c)
    assert "--no-sync" in probe
    assert run.uv_calls().index(syncs[0]) < run.uv_calls().index(probe)
    assert (branch / ".venv" / "bin").is_dir()


def test_a_second_install_of_the_same_lock_syncs_nothing(tmp_path: Path) -> None:
    branch = tmp_path / "branch"
    revision = locked_checkout(branch)
    install(tmp_path, Venvs(), revision, branch)
    again = Venvs()
    result = install(tmp_path, again, revision, branch)
    assert result.status == "success", result.stderr
    assert [c for c in again.uv_calls() if "sync" in c] == []


def test_error_a_failed_build_refuses_the_install_and_leaves_no_sibling(
    tmp_path: Path,
) -> None:
    branch = tmp_path / "branch"
    revision = locked_checkout(branch)
    result = install(tmp_path, Venvs(sync_returncode=2), revision, branch)
    assert result.exit_code != 0
    assert "does not start from" in result.stderr
    assert not any(p.name.startswith(".venv.") for p in branch.iterdir())


def test_a_project_with_no_lock_keeps_the_unmanaged_probe(tmp_path: Path) -> None:
    branch = tmp_path / "branch"
    revision = make_checkout(branch)
    run = Venvs()
    result = install(tmp_path, run, revision, branch)
    assert result.status == "success", result.stderr
    assert "--no-sync" not in run.uv_calls()[0]


def test_the_programs_checked_include_the_workers_a_unit_contract_declares(
    tmp_path: Path,
) -> None:
    node = tmp_path / "src" / "pkg" / "node_a"
    node.mkdir(parents=True)
    (node / "runtime_a.py").write_text("", encoding="utf-8")
    (node / "runtime_b.py").write_text("", encoding="utf-8")
    (node / "contract.yaml").write_text(
        "worker:\n  module: pkg.node_a.runtime_b\n  also_serves:\n"
        "    - {module: pkg.node_a.absent}\n",
        encoding="utf-8",
    )
    units = {
        "a": {"module": "pkg.node_a.runtime_a"},
        "elsewhere": {"module": "other.module"},
    }
    assert HandlerRegistryUnits(units=units).unit_programs(tmp_path) == [
        "pkg.node_a.runtime_a",
        "pkg.node_a.runtime_b",
    ]
