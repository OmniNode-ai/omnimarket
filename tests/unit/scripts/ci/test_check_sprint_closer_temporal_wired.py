# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fixtures for the node-closer freeze check (OMN-27518).

RULING 2026-12-04T23:25:03Z: the Temporal closer replaces the node ticket closer, so a change
that adds a feature to the node closer while the Temporal schedule is declared is refused.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.validation import checker_node_ticket_closer_frozen as freeze
from omnimarket.validation.checker_node_ticket_closer_frozen import (
    find_freeze_violations,
    schedule_declared,
)
from tests.ci.lint_jobs import check_job

REPO = Path(__file__).resolve().parents[4]
NODE = "src/omnimarket/nodes/node_ticket_closer_scheduled_effect"

pytestmark = pytest.mark.unit

REFUSED_NEW_FUNCTION = f"""diff --git a/{NODE}/handlers/ticket_reader.py b/{NODE}/handlers/ticket_reader.py
--- a/{NODE}/handlers/ticket_reader.py
+++ b/{NODE}/handlers/ticket_reader.py
@@ -1,3 +1,6 @@
 import os
+
+def read_labels_too(ticket):
+    return []
"""

REFUSED_NEW_FILE = f"""diff --git a/{NODE}/handlers/new_feature.py b/{NODE}/handlers/new_feature.py
new file mode 100644
--- /dev/null
+++ b/{NODE}/handlers/new_feature.py
@@ -0,0 +1 @@
+X = 1
"""

ACCEPTED_REMOVAL = f"""diff --git a/{NODE}/handlers/ticket_reader.py b/{NODE}/handlers/ticket_reader.py
--- a/{NODE}/handlers/ticket_reader.py
+++ b/{NODE}/handlers/ticket_reader.py
@@ -1,4 +1,3 @@
 import os
-def old_helper():
-    return 1
"""

ACCEPTED_OTHER_NODE = """diff --git a/src/omnimarket/nodes/node_other/handler.py b/src/omnimarket/nodes/node_other/handler.py
--- a/src/omnimarket/nodes/node_other/handler.py
+++ b/src/omnimarket/nodes/node_other/handler.py
@@ -1 +1,3 @@
+def other():
+    return 1
"""


def test_refused_fixture_new_function() -> None:
    out = find_freeze_violations(REFUSED_NEW_FUNCTION, schedule_is_declared=True)
    assert out
    assert "read_labels_too" in out[0]


def test_refused_fixture_new_file() -> None:
    assert find_freeze_violations(REFUSED_NEW_FILE, schedule_is_declared=True)


def test_accepted_fixture_removal_only() -> None:
    assert find_freeze_violations(ACCEPTED_REMOVAL, schedule_is_declared=True) == []


def test_accepted_fixture_other_node() -> None:
    assert find_freeze_violations(ACCEPTED_OTHER_NODE, schedule_is_declared=True) == []


def test_accepted_when_schedule_not_declared() -> None:
    assert (
        find_freeze_violations(REFUSED_NEW_FUNCTION, schedule_is_declared=False) == []
    )


def test_schedule_declared_in_repo() -> None:
    assert schedule_declared((REPO / freeze.UNITS).read_text()) is True


def test_schedule_not_declared_without_entry() -> None:
    assert schedule_declared("worker: {also_serves: []}") is False


_BASE = "VALUE = 0\n"
_FEATURE = "def read_labels_too():\n    return []\n"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            *args,
        ],
        cwd=root,
        env=scrub_git_location_env(),
        capture_output=True,
        check=True,
    )


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in tuple(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(freeze, "REPO_ROOT", root)
    _git(root, "init", "-b", "origin/dev")
    units = root / freeze.UNITS
    units.parent.mkdir(parents=True)
    units.write_text("worker:\n  also_serves:\n    - name: sprint-closer\n")
    target = root / NODE / "handler.py"
    target.parent.mkdir(parents=True)
    target.write_text(_BASE)
    _git(root, "add", ".")
    _git(root, "commit", "-m", "base")
    _git(root, "branch", "candidate")
    # The same feature upstream would hide the finding in a direct tip comparison.
    target.write_text(_BASE + _FEATURE)
    _git(root, "commit", "-am", "upstream")
    _git(root, "switch", "candidate")
    return root


def test_staged_uses_index_for_feature_and_schedule(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = checkout / NODE / "handler.py"
    target.write_text(_BASE + _FEATURE)
    _git(checkout, "add", ".")
    target.write_text(_BASE)
    assert freeze.main(["--base", "origin/dev"]) == 0
    (checkout / freeze.UNITS).write_text("worker: {also_serves: []}\n")
    assert freeze.main(["--staged"]) == 1
    assert "read_labels_too" in capsys.readouterr().err


def test_staged_accepts_removal_while_ci_still_checks_committed_feature(
    checkout: Path,
) -> None:
    target = checkout / NODE / "handler.py"
    target.write_text(_BASE + _FEATURE)
    _git(checkout, "commit", "-am", "candidate feature")
    target.write_text(_BASE)
    _git(checkout, "add", ".")
    target.write_text(_BASE + _FEATURE)
    # An unstaged schedule change must not exempt a committed feature in CI.
    (checkout / freeze.UNITS).write_text("worker: {also_serves: []}\n")
    assert freeze.main(["--base", "origin/dev"]) == 1
    assert freeze.main(["--staged"]) == 0


def test_staged_retains_committed_finding_from_branch_merge_base(
    checkout: Path,
) -> None:
    target = checkout / NODE / "handler.py"
    target.write_text(_BASE + _FEATURE)
    _git(checkout, "commit", "-am", "candidate feature")
    target.write_text("VALUE = 1\n" + _FEATURE)
    _git(checkout, "add", ".")
    assert freeze.main(["--staged"]) == 1


def test_staged_schedule_comes_from_index_even_when_head_and_worktree_agree(
    checkout: Path,
) -> None:
    target = checkout / NODE / "handler.py"
    target.write_text(_BASE + _FEATURE)
    _git(checkout, "commit", "-am", "candidate feature")
    units = checkout / freeze.UNITS
    declared = units.read_text()
    units.write_text("worker: {also_serves: []}\n")
    _git(checkout, "add", ".")
    units.write_text(declared)
    # Only the proposed tree lacks a schedule. CI still checks the committed one.
    assert freeze.main(["--staged"]) == 0
    assert freeze.main(["--base", "origin/dev"]) == 1


class TestWiring:
    def test_precommit_and_ci_run_the_check(self) -> None:
        cfg = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text())
        entries = {
            h["id"]: h["entry"]
            for r in cfg["repos"]
            if r.get("repo") == "local"
            for h in r["hooks"]
        }
        assert "--staged" in entries["node-ticket-closer-frozen"].split()
        ci = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text())
        job = check_job(ci, "sprint-closer-temporal-wired")
        runs = " ".join(s.get("run", "") for s in job["steps"])
        assert "omnimarket.validation.checker_node_ticket_closer_frozen" in runs
        assert "--base" in runs
        assert "--staged" not in runs
