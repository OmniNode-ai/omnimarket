# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27099 AC21 -- a test unit its time limit cannot cover is refused unstarted."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
)
from tests.nodes.node_lab_work_unit_effect import test_output_facts_runner as runner

pytestmark = pytest.mark.unit

SLOW = "tests/slow/test_a.py"
OTHER = "tests/slow/test_b.py"


class _NoStore:
    async def read(self, folder: str, key: str) -> None:
        return None


def _tree(root: Path, record: str | None = None) -> None:
    """Two test files; 500 recorded seconds in the main record, 400 in an entry."""
    for name in (SLOW, OTHER, "tests/fast/test_c.py"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_x():\n    pass\n", encoding="utf-8")
    config = root / "config" / "test_file_durations.d"
    config.mkdir(parents=True)
    main = record if record is not None else json.dumps({SLOW: 500.0, "gone.py": 9e9})
    (config.parent / "test_file_durations.json").write_text(main, encoding="utf-8")
    (config / "b.json").write_text(json.dumps({OTHER: 400.0}), encoding="utf-8")


def _judge(tree: Path, *words: str, limit: int = 600, **env: str) -> str:
    return HandlerLabWorkUnitEffect.recorded_time_refusal(
        ["uv", "run", "pytest", *words], tree, env, limit
    )


@pytest.mark.asyncio
async def test_unit_refused_when_recorded_time_exceeds_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("OMNI_HOME", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "origin" / "OmniNode-ai" / "sample.git"
    repo.mkdir(parents=True)
    _tree(repo)

    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        return subprocess.run(
            ["git", "-C", str(repo), *identity, *args],
            check=True,
            capture_output=True,
            text=True,
            env=scrub_git_location_env(os.environ),
        ).stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    handler = HandlerLabWorkUnitEffect(
        "h1", runner.executor(tmp_path), settings_store=_NoStore()
    )
    request = runner.unit(
        git("rev-parse", "HEAD"),
        argv=[sys.executable, "-m", "pytest", "tests/slow", "--no-header"],
        kind="test",
        timeout_seconds=600,
        receipt_output_bytes=100,
    )

    receipt = await handler.handle(request)

    assert receipt.status == EnumLabWorkUnitStatus.REFUSED
    assert receipt.exit_code is None
    assert "900 recorded seconds" in receipt.detail
    assert "time limit of 600 seconds" in receipt.detail
    assert receipt.output_facts is not None
    assert receipt.output_facts.execution == "not_started"
    assert not (tmp_path / "work" / "logs" / f"{request.work_unit_id}.log").exists()
    assert not (tmp_path / "work" / "runs" / request.work_unit_id).exists()


@pytest.mark.parametrize(
    "words",
    [
        (SLOW, OTHER),
        ("tests",),
        (".",),
        ("./tests/slow/",),
        (SLOW, OTHER, "-m", "not kafka"),
        (SLOW, OTHER, "-n", "0"),
        (SLOW, OTHER, "-n4", "-p", "no:xdist"),
        ("--cov", "--tb=short", "tests/slow"),
        ("--", "tests/slow"),
        ("-qx", "tests/slow"),
    ],
)
def test_refused(tmp_path: Path, words: tuple[str, ...]) -> None:
    _tree(tmp_path)
    assert "900 recorded seconds" in _judge(tmp_path, *words)


@pytest.mark.parametrize(
    "words",
    [
        (),
        (SLOW,),
        (SLOW, SLOW),
        ("tests/fast",),
        ("tests/none.py",),
        ("",),
        ("tests/slow", "-n", "2"),
        ("tests/slow", "-n=4"),
        ("tests/slow", "--numprocesses=auto"),
        ("tests/slow", "-n", "many"),
        ("tests/slow", "-k", "one"),
        ("tests/slow", "-kone"),
        ("tests/slow", "-xvk", "one"),
        ("tests/slow", "-m", "slow"),
        ("tests/slow", "--splits", "20", "--group", "1"),
        ("tests/slow", "--collect-only"),
        ("tests/slow", "--ignore", OTHER),
        (f"{SLOW}::test_x", f"{OTHER}::test_x"),
        ("--rootdir", "tests", "tests/fast"),
    ],
)
def test_not_refused(tmp_path: Path, words: tuple[str, ...]) -> None:
    _tree(tmp_path)
    assert _judge(tmp_path, *words, PYTEST_XDIST_AUTO_NUM_WORKERS="2") == ""


def test_the_limit_itself_is_covered(tmp_path: Path) -> None:
    _tree(tmp_path)
    assert _judge(tmp_path, "tests/slow", limit=900) == ""
    assert _judge(tmp_path, "tests/slow", limit=899) != ""


def test_workers_from_the_environment_and_the_repository(tmp_path: Path) -> None:
    _tree(tmp_path)
    assert _judge(tmp_path, "tests/slow", PYTEST_ADDOPTS="-n 4") == ""
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = "-n 4"\n', encoding="utf-8"
    )
    assert _judge(tmp_path, "tests/slow") == ""
    assert _judge(tmp_path, "tests/slow", "-n", "0") != ""


@pytest.mark.parametrize("record", ["not json", "[1]", "{}"])
def test_an_unreadable_main_record_leaves_the_entries(
    tmp_path: Path, record: str
) -> None:
    _tree(tmp_path, record)
    assert _judge(tmp_path, "tests/slow") == ""
    assert "400 recorded seconds" in _judge(tmp_path, "tests/slow", limit=300)


def test_a_repository_with_no_record_runs(tmp_path: Path) -> None:
    (tmp_path / "test_a.py").write_text("", encoding="utf-8")
    assert _judge(tmp_path, "test_a.py", limit=1) == ""


def test_a_command_that_is_no_pytest_run_is_not_judged(tmp_path: Path) -> None:
    _tree(tmp_path)
    for command in (["ruff", "check", "tests"], ["uv", "run", "--with", "pytest"]):
        assert (
            HandlerLabWorkUnitEffect.recorded_time_refusal(command, tmp_path, {}, 1)
            == ""
        )
