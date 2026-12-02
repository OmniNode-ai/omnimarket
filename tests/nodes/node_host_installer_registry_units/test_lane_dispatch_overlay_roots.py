# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane dispatch unit carries the host's declared overlay root (OMN-26424).

The lanes the dispatcher places run the repository's commit checks, among them the undeclared-read check, which reads the
declared_settings register under ONEX_SKILL_OVERLAY_ROOTS. A lane started from a unit that sets no such root ran that check to
exit 3 (UNREAD). The unit declares the root the declared way: the host-table placeholder, the clone of the settings repository the host's own lab_hosts
row declares, never a path written for one host.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_overlay_root_declared_by_host_table import (
    BREW_PYTHON,
    LINUX_PYTHON,
    OVERLAYS_REPO,
    ROOTS,
    handler,
    overlays_clone,
    row,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def brew_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path in (BREW_PYTHON, LINUX_PYTHON),
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


CLONE = OVERLAYS_REPO.split("/")[1]
UNIT = "lane-dispatch-systemd"
ENTRY = "src/omnimarket/nodes/node_lane_dispatch_intake_effect/runtime_lane_dispatch_tick.py"
CHECK = (
    "omnimarket.nodes.node_undeclared_read_check_compute.runtime_undeclared_read_check"
)
PLANTED = (
    "diff --git a/src/x.py b/src/x.py\n--- a/src/x.py\n+++ b/src/x.py\n"
    '@@ -0,0 +1 @@\n+import os; os.environ["NOT_DECLARED_ANYWHERE_X"]\n'
)


def render(tmp_path: Path, host: str, clone_path: str) -> str:
    make_checkout(tmp_path / "omni" / "omnimarket", entry=ENTRY)
    result = handler((row(host, **{CLONE: overlays_clone(clone_path)}),)).handle(
        request(tmp_path, unit=UNIT, mode="dry-run", host_name=host)
    )
    assert result.status == "success", result.stderr
    return result.rendered


def test_the_unit_declares_the_root_from_the_host_table_and_refuses_a_worktree() -> (
    None
):
    unit = load_units()[UNIT]
    assert unit["environment"][ROOTS] == "{" + CLONE + "_root}"
    assert ROOTS in unit["environment_path_overrides"]
    assert unit["environment_refuse_worktree_paths"] == [ROOTS]


def test_each_host_gets_the_root_its_own_row_declares(tmp_path: Path) -> None:
    beside = render(tmp_path / "a", "h202", f"/data/omninode/{CLONE}")
    assert f'"{ROOTS}=/data/omninode/{CLONE}/{CLONE}"' in beside
    under = render(tmp_path / "b", "h051", f"$OMNI_HOME/{CLONE}")
    assert f'"{ROOTS}={tmp_path}/b/omni/{CLONE}/{CLONE}"' in under


def test_the_check_exits_1_not_3_under_the_rendered_root(tmp_path: Path) -> None:
    """Positive control: without a root the check is UNREAD (3); with the declared root it judges the diff (1)."""
    root = tmp_path / "clone" / CLONE
    (root / "declared_settings").mkdir(parents=True)
    (root / "declared_settings" / "overlay.yaml").write_text(
        "schema_version: 1\ndeclared_at: 2026-11-22T00:55:00Z\ndeclared_env: []\n",
        encoding="utf-8",
    )
    rendered = render(tmp_path / "r", "h051", str(tmp_path / "clone"))
    found = re.search(rf'"{ROOTS}=([^"]*)"', rendered)
    assert found is not None
    value = found.group(1)
    assert value == str(root)
    diff = tmp_path / "change.diff"
    diff.write_text(PLANTED, encoding="utf-8")

    def run(roots: str) -> int:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                CHECK,
                "--diff-file",
                str(diff),
                "--" + CLONE + "-root",
                roots,
            ],
            capture_output=True,
            text=True,
            check=False,
        ).returncode

    assert run("") == 3
    assert run(value) == 1
