# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host with no /proc (macOS) reads live working directories with lsof, so its sweep closes lanes (OMN-23404)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lane_closeout_sweep_effect.handlers import (
    handler_lane_closeout_sweep as handler,
)
from omnimarket.nodes.node_lane_closeout_sweep_effect.handlers.handler_lane_closeout_sweep import (
    HandlerLaneCloseoutSweep,
    _inside,
)
from tests.nodes.node_lane_closeout_sweep_effect.test_golden_chain_lane_closeout_sweep import (
    FILL_LANE,
    Host,
    request,
)

pytestmark = pytest.mark.unit

REAL_RUN: Any = subprocess.run
LANE_CWD = "/".join(["", "Users", "x", "lab-run", "runs", "rlane-a-1a2b3c"])
LSOF_OUT = f"p176\nfcwd\nn/\np389\nfcwd\nn{LANE_CWD}\n"


def fake_lsof(stdout: str, code: int = 0) -> object:
    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        if argv[0] != "lsof":  # the sweep's git calls share the subprocess module
            return REAL_RUN(argv, **kw)
        assert argv[:2] == ["lsof", "-a"]
        return subprocess.CompletedProcess(argv, code, stdout, "")

    return run


def test_lsof_output_is_read_as_working_directories() -> None:
    assert handler.parse_lsof_cwds(LSOF_OUT) == ["/", LANE_CWD]


def test_lsof_partial_exit_still_counts_the_lines_it_printed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handler.subprocess, "run", fake_lsof(LSOF_OUT, code=1))
    assert handler._lsof_cwds() == ["/", LANE_CWD]


def test_a_host_that_cannot_run_lsof_says_it_cannot_say(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The failing control: no reading, so the sweep leaves every lane alone (None), never closes one blind."""

    def missing(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        if argv[0] != "lsof":
            return REAL_RUN(argv, **kw)
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(handler.subprocess, "run", missing)
    assert handler._lsof_cwds() is None
    monkeypatch.setattr(handler.subprocess, "run", fake_lsof("", code=2))
    assert handler._lsof_cwds() is None


def test_the_sweep_skips_a_lane_an_lsof_read_shows_in_use_and_closes_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(tmp_path)
    tree = host.lane(FILL_LANE)
    monkeypatch.setattr(
        handler.subprocess, "run", fake_lsof(f"p1\nfcwd\nn{tree}/sub\n")
    )
    used = HandlerLaneCloseoutSweep(live_cwds=handler._lsof_cwds).handle(
        request(tmp_path)
    )
    assert tree.exists()
    assert used.skipped_live == (FILL_LANE,)
    monkeypatch.setattr(handler.subprocess, "run", fake_lsof("p1\nfcwd\nn/\n"))
    freed = HandlerLaneCloseoutSweep(live_cwds=handler._lsof_cwds).handle(
        request(tmp_path)
    )
    assert not tree.exists()
    assert [r.lane for r in freed.closed] == [FILL_LANE]


# OMN-23404: on h051 and h053 ~/lab-run is a symlink to /data/lab-run and /proc/<pid>/cwd names the resolved
# path, so the liveness check never matched and the sweep removed running landing workers' run directories.
def _symlinked_root(tmp_path: Path) -> tuple[Path, Path]:
    real = tmp_path / "data" / "lab-run"
    (real / "runs" / "landing-L1-abc123.ctx" / "landing-L1-abc123").mkdir(parents=True)
    (real / "runs" / "landing-L10-abc123.ctx").mkdir(parents=True)
    link = tmp_path / "home" / "lab-run"
    link.parent.mkdir()
    link.symlink_to(real)
    return real, link


def test_a_cwd_under_the_resolved_target_of_a_symlinked_root_is_inside(
    tmp_path: Path,
) -> None:
    real, link = _symlinked_root(tmp_path)
    context = link / "runs" / "landing-L1-abc123.ctx"
    live_cwd = str(real / "runs" / "landing-L1-abc123.ctx" / "landing-L1-abc123")
    assert _inside([live_cwd], context)


def test_an_unrelated_cwd_is_not_inside(tmp_path: Path) -> None:
    real, link = _symlinked_root(tmp_path)
    context = link / "runs" / "landing-L1-abc123.ctx"
    assert not _inside([str(real / "runs" / "landing-L10-abc123.ctx")], context)


def test_a_missing_path_still_matches_by_its_own_spelling() -> None:
    assert _inside(["/nowhere/runs/x.ctx/x"], Path("/nowhere/runs/x.ctx"))
