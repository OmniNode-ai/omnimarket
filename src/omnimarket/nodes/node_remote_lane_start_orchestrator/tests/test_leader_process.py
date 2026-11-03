# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts the fill relies on, with a real posix leader process (plan task T15, AC9).

The leader is the node's own entry (``python -m ...node_remote_lane_start_orchestrator``) run as a child
process over the real ssh transport on the launching host, so the engine is a real detached child.
The CLAIM carries the lane name and ``key=`` it was given, only the leader appended it, and the
engine is in another session than the leader.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from omnibase_spi.contracts.services import ModelLaneHostPoolSnapshot

from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.support import (
    LANE,
    host_reading,
    overlay_values,
    run_request,
)
from tests.node_overlay_support import install_node_overlay

pytestmark = pytest.mark.unit

SETSID_WRAPPER = [
    sys.executable,
    "-c",
    "import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])",
]
ENGINE_PROGRAM = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getsid(0)) + ' ' + str(os.getpgid(0))); time.sleep(1)"


def _git(args: list[str], cwd: Path) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.test",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.test",
        },
    )
    return done.stdout.strip()


def test_fill_contract_facts(tmp_path: Path) -> None:
    registry = tmp_path / "registry"
    repo = registry / "example"
    repo.mkdir(parents=True)
    _git(["init", "-q"], repo)
    (repo / "file.txt").write_text("x", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "init"], repo)
    sha = _git(["rev-parse", "HEAD"], repo)

    ledger = tmp_path / "ledger.md"
    ledger.touch()
    callers = tmp_path / "callers.log"
    engine_session = tmp_path / "engine.session"
    stub = Path(__file__).with_name("stub_ledger_writer.py")
    values = {
        **overlay_values(tmp_path),
        "ledger_command": [sys.executable, str(stub), str(ledger), str(callers)],
        "detach_argv": SETSID_WRAPPER,
        "home_candidates": [str(registry)],
        "engine_argv": [sys.executable, "-c", ENGINE_PROGRAM, str(engine_session)],
        "poll_interval_seconds": 0.2,
    }
    roots = tmp_path / "overlays"
    install_node_overlay(pytest.MonkeyPatch(), roots, "remote_lane_start", values)
    snapshot = ModelLaneHostPoolSnapshot(
        readings=(host_reading("local-host", local=True, target=None),)
    )
    Path(str(values["pool_snapshot_path"])).write_text(
        snapshot.model_dump_json(), encoding="utf-8"
    )
    request = run_request(sha=sha, key="floor:line-9:task-9")

    leader = subprocess.Popen(
        [sys.executable, "-m", "omnimarket.nodes.node_remote_lane_start_orchestrator"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "ONEX_SKILL_OVERLAY_ROOTS": str(roots)},
    )
    out, err = leader.communicate(request.model_dump_json(), timeout=120)
    assert leader.returncode == 0, (out, err)

    claims = [
        r for r in ledger.read_text(encoding="utf-8").splitlines() if " | CLAIM | " in r
    ]
    assert len(claims) == 1
    assert f"lane={LANE}" in claims[0]
    assert "key=floor:line-9:task-9" in claims[0]
    # Only the leader appended: every call of the ledger writer came from the leader's pid.
    assert set(callers.read_text(encoding="utf-8").split()) == {str(leader.pid)}
    # The engine ran in a session of its own, not the leader's (the leader has exited; its session is the test's).
    engine_sid, engine_pgid = (
        int(part) for part in engine_session.read_text(encoding="utf-8").split()
    )
    assert engine_sid != os.getsid(0)
    assert engine_sid == engine_pgid
    assert any(line.startswith("OK remote-lane") for line in out.splitlines()), out
    time.sleep(0)
