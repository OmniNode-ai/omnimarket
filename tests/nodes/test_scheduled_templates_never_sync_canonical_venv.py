# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No scheduled-job template syncs the canonical clone's venv (OMN-19998).

``uv run --frozen --project <clone>`` brings the clone's environment to its lock before the module runs, an in-place,
non-atomic write that swaps ``omnibase_core`` under every process importing from that venv (the landing controller's
goal-rule loader read a half-written package). A launchd or systemd template under ``scripts/`` that runs uv on the
canonical clone therefore carries ``--no-sync``; the clone's venv is changed only by its declared reconcile path.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
SUFFIXES = (".plist.template", ".service.template", ".plist", ".service")
UV_RUN = re.compile(r"\buv run\b[^<\n']*")
TEMPLATES = sorted(path for path in SCRIPTS.rglob("*") if path.name.endswith(SUFFIXES))


def _uv_runs(path: Path) -> list[str]:
    return UV_RUN.findall(path.read_text())


def test_the_positive_control_finds_the_retention_templates() -> None:
    names = {path.name for path in TEMPLATES if _uv_runs(path)}
    assert {
        "ai.omninode.retention-cleanup.plist.template",
        "ai.omninode.host-retention.plist.template",
        "onex-retention-cleanup.service.template",
    } <= names


def test_a_run_without_no_sync_is_detected() -> None:
    (bad,) = UV_RUN.findall(
        "exec env -u PYTHONPATH uv run --frozen --project x python -m m"
    )
    assert "--no-sync" not in bad


@pytest.mark.parametrize(
    "path", [p for p in TEMPLATES if _uv_runs(p)], ids=lambda p: p.name
)
def test_every_uv_run_in_a_scheduled_template_is_no_sync(path: Path) -> None:
    for run in _uv_runs(path):
        assert "--no-sync" in run, f"{path.name}: {run}"
