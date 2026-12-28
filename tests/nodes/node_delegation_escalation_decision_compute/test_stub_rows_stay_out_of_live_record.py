# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC35: a test of the delegation nodes writes no stub-model record
to a live bus or store."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.unit


def _run_beside_a_node(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run pytest beside a node with the spool kept in tmp_path and no broker."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("PYTEST_")
    }
    env["KAFKA_BOOTSTRAP_SERVERS"] = "broker.invalid:9092"
    env["ONEX_EMIT_EFFECT_SPOOL_ONLY"] = "1"
    env["ONEX_EMIT_EFFECT_SPOOL_DIR"] = str(tmp_path / "live-events")
    env["OMNIMARKET_PROJECTION_RUNTIME_BINDING_OVERLAY"] = str(
        tmp_path / "binding.yaml"
    )
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def test_stub_rows_stay_out_of_live_record(tmp_path: Path) -> None:
    result = _run_beside_a_node(
        tmp_path,
        "src/omnimarket/nodes/node_delegation_escalation_decision_compute"
        "/tests/test_handler_escalation_decision.py",
        "-k",
        "local",
    )
    assert re.search(r"[1-9]\d* passed", result.stdout), result.stdout
    stubs = [
        path
        for path in (tmp_path / "live-events").rglob("*.json")
        if "stub-a" in path.read_text(encoding="utf-8")
        or "stub-b" in path.read_text(encoding="utf-8")
    ]
    assert stubs == []


def test_stub_rows_stay_out_of_live_record_store(tmp_path: Path) -> None:
    result = _run_beside_a_node(
        tmp_path,
        "src/omnimarket/nodes/node_event_emit_effect/tests/test_node_tests_stay_off_the_bus.py",
    )
    assert result.returncode == 0, result.stdout
