# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab test run keeps no pytest folders, has a stored file-entry budget and leaves no copies."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_lab_work_unit_effect import protocols
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_settings import (
    ModelLabWorkSettings,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)

pytestmark = pytest.mark.unit

REASON = "file-entry-budget-exceeded"


def _reader(value: str | None) -> Callable[[str], ModelLabWorkSettings]:
    """A stored record holding ``value`` as the budget, read as the store's document is read."""

    def read(overlay_id: str) -> ModelLabWorkSettings:
        document: dict[str, object] = {}
        if value is not None:
            document["file_entry_budget"] = int(value) if value.isdigit() else value
        return ModelLabWorkSettings.model_validate_json(json.dumps(document))

    return read


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _run(
    tmp_path: Path,
    script: str,
    *,
    budget: str | None,
    kind: str = "test",
    timeout: int = 60,
    stored: bool = True,
) -> ModelLabWorkUnitReceipt:
    origin = tmp_path / "origin" / "OmniNode-ai" / "demo.git"
    origin.mkdir(parents=True)
    _git(origin, "init", "-q")
    _git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    (origin / "run.py").write_text(script, encoding="utf-8")
    _git(origin, "add", "run.py")
    _git(origin, "commit", "-q", "-m", "run")
    sha = _git(origin, "rev-parse", "HEAD")
    handler = HandlerLabWorkUnitEffect(
        "h1",
        protocols.LocalShellLabWorkExecutor(
            tmp_path / "work", url_base=f"file://{tmp_path / 'origin'}"
        ),
        allowed_executables=frozenset({Path(sys.executable).name}),
        # stored=False: the handler's own read of the settings store.
        **({"settings_reader": _reader(budget)} if stored else {}),
    )
    request = ModelLabWorkUnitRequest(
        work_unit_id="unit-budget-0001",
        target_host="h1",
        repo="OmniNode-ai/demo",
        commit_sha=sha,
        argv=[sys.executable, "run.py"],
        kind=kind,
        timeout_seconds=timeout,
        lane="lane-a",
    )
    return asyncio.run(handler.handle(request))


def _leftovers(tmp_path: Path) -> list[Path]:
    root = tmp_path / "work" / "tmp"
    return list(root.iterdir()) if root.exists() else []


_COPIES = """
import os, pathlib, sys
base = pathlib.Path(os.environ["TMPDIR"]) / "copies"
base.mkdir()
for i in range({count}):
    (base / str(i)).write_text("x")
"""


def test_test_run_gets_retention_failed_and_count_one(tmp_path: Path) -> None:
    script = "import os\nprint(os.environ.get('PYTEST_ADDOPTS'))\nprint(os.environ['TMPDIR'])\n"
    receipt = _run(tmp_path, script, budget=None)
    assert receipt.exit_code == 0, receipt
    assert "-o tmp_path_retention_policy=failed" in receipt.output_tail
    assert "-o tmp_path_retention_count=1" in receipt.output_tail
    assert str(tmp_path / "work" / "tmp") in receipt.output_tail


# A suite run by the unit: its second test starts a pytest of its own, which
# inherits the temp root and the options, and its third test needs tmp_path.
_SUITE_WITH_A_NESTED_PYTEST = '''
import pathlib, subprocess, sys

suite = """
import subprocess, sys

PASSED = []

def test_first(tmp_path):
    PASSED.append(tmp_path)

def test_second_starts_a_nested_pytest():
    subprocess.run(
        [sys.executable, "-m", "pytest", "test_nested.py", "-q", "-p", "no:cacheprovider"],
        check=True,
    )

def test_third_uses_tmp_path(tmp_path):
    assert not PASSED[0].exists(), "a passed test's folder is removed during the run"
    (tmp_path / "x").write_text("x")
"""
pathlib.Path("pytest.ini").write_text("[pytest]\\n")
pathlib.Path("test_suite.py").write_text(suite)
pathlib.Path("test_nested.py").write_text("def test_inner(tmp_path):\\n    pass\\n")
sys.exit(
    subprocess.run(
        [sys.executable, "-m", "pytest", "test_suite.py", "-q", "-p", "no:cacheprovider"]
    ).returncode
)
'''


def test_nested_pytest_does_not_remove_the_running_suites_temp_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the contract's options, not those of the run this test is part of.
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    receipt = _run(tmp_path, _SUITE_WITH_A_NESTED_PYTEST, budget=None, timeout=300)
    assert receipt.exit_code == 0, receipt.output_tail
    assert "3 passed" in receipt.output_tail
    assert _leftovers(tmp_path) == []


def test_pytest_temp_root_of_the_host_does_not_lead_copies_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTEST_DEBUG_TEMPROOT", str(tmp_path / "elsewhere"))
    script = "import os\nprint(os.environ['PYTEST_DEBUG_TEMPROOT'])\n"
    receipt = _run(tmp_path, script, budget=None)
    assert str(tmp_path / "work" / "tmp") in receipt.output_tail, receipt


def test_run_over_its_file_budget_is_ended_with_the_named_reason(
    tmp_path: Path,
) -> None:
    script = _COPIES.format(count=200) + "import time\ntime.sleep(50)\n"
    receipt = _run(tmp_path, script, budget="50")
    assert receipt.status is EnumLabWorkUnitStatus.INFRA_ERROR, receipt
    assert receipt.detail.startswith(REASON), receipt.detail
    assert receipt.duration_seconds < 40
    assert _leftovers(tmp_path) == []


def test_run_that_ends_over_budget_before_a_poll_is_still_named(
    tmp_path: Path,
) -> None:
    receipt = _run(tmp_path, _COPIES.format(count=200), budget="50")
    assert receipt.detail.startswith(REASON), receipt.detail
    assert _leftovers(tmp_path) == []


def test_copies_are_removed_when_the_run_fails(tmp_path: Path) -> None:
    script = _COPIES.format(count=5) + "os.chmod(base, 0o500)\nsys.exit(3)\n"
    receipt = _run(tmp_path, script, budget="1000")
    assert receipt.exit_code == 3, receipt
    assert _leftovers(tmp_path) == []


def test_without_a_stored_budget_the_run_completes_and_says_so(tmp_path: Path) -> None:
    receipt = _run(tmp_path, _COPIES.format(count=200), budget=None)
    assert receipt.exit_code == 0, receipt
    assert "file-entry budget not stored" in receipt.detail
    assert _leftovers(tmp_path) == []


def test_a_budget_that_is_not_a_positive_number_is_not_applied(tmp_path: Path) -> None:
    receipt = _run(tmp_path, _COPIES.format(count=200), budget="lots")
    assert receipt.exit_code == 0, receipt
    assert "file-entry budget not read" in receipt.detail


def test_a_build_is_not_held_to_the_test_budget(tmp_path: Path) -> None:
    receipt = _run(tmp_path, _COPIES.format(count=200), budget="50", kind="build")
    assert receipt.exit_code == 0, receipt
    assert _leftovers(tmp_path) == []
