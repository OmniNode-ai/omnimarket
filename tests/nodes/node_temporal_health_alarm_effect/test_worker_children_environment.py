# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The worker's children run from the real folder of the environment it was started with (OMN-28506)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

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
