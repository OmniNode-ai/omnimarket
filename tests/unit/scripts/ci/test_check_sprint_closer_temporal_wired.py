# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fixtures for the node-closer freeze check (OMN-27518).

RULING 2026-12-04T23:25:03Z: the Temporal closer replaces the node ticket closer, so a change
that adds a feature to the node closer while the Temporal schedule is declared is refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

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
    assert schedule_declared(REPO) is True


def test_schedule_not_declared_without_entry(tmp_path: Path) -> None:
    unit = (
        tmp_path
        / "src/omnimarket/nodes/node_temporal_health_alarm_effect/contract.yaml"
    )
    unit.parent.mkdir(parents=True)
    unit.write_text(yaml.safe_dump({"worker": {"also_serves": []}}))
    assert schedule_declared(tmp_path) is False


class TestWiring:
    def test_precommit_and_ci_run_the_check(self) -> None:
        cfg = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text())
        ids = {
            h["id"]
            for r in cfg["repos"]
            if r.get("repo") == "local"
            for h in r["hooks"]
        }
        assert "node-ticket-closer-frozen" in ids
        ci = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text())
        job = check_job(ci, "sprint-closer-temporal-wired")
        runs = " ".join(s.get("run", "") for s in job["steps"])
        assert "omnimarket.validation.checker_node_ticket_closer_frozen" in runs
