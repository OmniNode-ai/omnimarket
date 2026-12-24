# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The persistent worker ends when its checkout advances in a file a hosted worker module imports (OMN-26935 AC5)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_temporal_health_alarm_effect import (
    runtime_temporal_worker as worker,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_worker_revision import (
    HandlerTemporalWorkerRevision,
)

HOSTED = "pkg.node_hosted"


def _git(project: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(project: Path, name: str, text: str) -> None:
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "--no-gpg-sign", "-m", name)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    for name, text in {
        "src/pkg/__init__.py": "",
        "src/pkg/node_hosted/__init__.py": "",
        "src/pkg/node_hosted/__main__.py": "from .worker import run\n",
        "src/pkg/node_hosted/worker.py": "def run():\n    from pkg import shared\n",
        "src/pkg/shared.py": "VALUE = 1\n",
        "src/pkg/unrelated.py": "VALUE = 1\n",
    }.items():
        _commit(tmp_path, name, text)
    return tmp_path


def _watch(checkout: Path) -> worker.RevisionWatch:
    return worker.revision_watch(
        HandlerTemporalWorkerRevision(),
        checkout,
        (HOSTED,),
        poll_s=0.05,
        git_timeout_s=30,
    )


@pytest.mark.unit
def test_worker_revision_advanced_names_only_files_a_hosted_module_imports(
    checkout: Path,
) -> None:
    watch = _watch(checkout)
    assert watch.changed() == []
    _commit(checkout, "src/pkg/unrelated.py", "VALUE = 2\n")
    assert watch.changed() == []
    _commit(checkout, "src/pkg/shared.py", "VALUE = 2\n")
    assert watch.changed() == ["src/pkg/shared.py"]


@pytest.mark.unit
def test_worker_revision_advanced_ends_the_unit_with_a_failure_while_work_runs(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    watch = _watch(checkout)
    advance = threading.Timer(
        0.5, _commit, (checkout, "src/pkg/node_hosted/worker.py", "def run(): ...\n")
    )
    advance.start()
    code = worker.supervise(
        [[sys.executable, "-c", "import time; time.sleep(120)"]],
        {},
        poll_interval=0.05,
        grace=5.0,
        watch=watch,
    )
    advance.join()
    assert code == worker.EXIT_REVISION_ADVANCED != 0
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["changed"] == ["src/pkg/node_hosted/worker.py"]


@pytest.mark.unit
def test_worker_revision_advanced_is_not_watched_without_a_readable_checkout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _watch(tmp_path).changed() == []
    assert "revision_unread" in capsys.readouterr().out


@pytest.mark.unit
def test_worker_revision_advanced_closure_covers_the_real_hosted_modules() -> None:
    """The closure over this checkout reaches each declared worker module and a module it imports."""
    project = Path(__file__).parents[3]
    settings = worker.worker_settings()
    modules = tuple(worker.declared_queues(settings).values())
    watch = worker.revision_watch(
        HandlerTemporalWorkerRevision(),
        project,
        modules,
        poll_s=float(settings["revision_poll_s"]),
        git_timeout_s=float(settings["revision_git_timeout_s"]),
    )
    root = "src/omnimarket/nodes"
    assert f"{root}/node_sprint_closer_effect/__main__.py" in watch.loaded_files
    assert f"{root}/node_prove_running_workflow/__main__.py" in watch.loaded_files
    assert len(watch.loaded_files) > len(modules)
