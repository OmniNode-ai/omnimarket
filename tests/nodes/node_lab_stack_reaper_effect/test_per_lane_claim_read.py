# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reaper reads claims per stack lane, never the whole 14-day window."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_stack_reaper_effect.handlers.handler_lab_stack_reaper import (
    SNAPSHOT_SCRIPT,
    HandlerLabStackReaper,
)
from omnimarket.nodes.node_lab_stack_reaper_effect.handlers.lab_stack_support import (
    Completed,
)
from omnimarket.nodes.node_lab_stack_reaper_effect.models import (
    ModelLabStackReaperRequest,
)

from .test_lab_stack_reaper_effect import PROJECT, Env, row

pytestmark = pytest.mark.unit


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path / "subject")


PEER_ROWS_PER_FILE = 3000
READ_BOUND_BYTES = 64 * 1024


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _lease_now(env: Env, *, terminal: bool = True) -> list[str]:
    """Lease PROJECT to `worker` on a claim minted now (the script reads the real clock)."""
    claimed = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    env.store.add(PROJECT, "worker", _stamp(claimed), "two", ())
    rows = [row("CLAIM", _stamp(claimed))]
    if terminal:
        rows.append(
            row(
                "TERMINAL",
                _stamp(claimed + timedelta(minutes=1)),
                closes=_stamp(claimed),
            )
        )
    return rows


def _big_ledger(env: Env, own: list[str]) -> None:
    """Archives and a live ledger holding far more peer rows than one read slice."""
    archive = env.ledger.parent / "archive"
    archive.mkdir()
    today = datetime.now(UTC).replace(microsecond=0)
    for days in (4, 3, 2, 1):
        day = today - timedelta(days=days)
        peers = [
            row("CLAIM", _stamp(day - timedelta(seconds=n)), lane=f"peer{n}")
            for n in range(PEER_ROWS_PER_FILE)
        ]
        (archive / f"ledger_{day:%Y-%m-%d}-split.md").write_text(
            "\n".join(peers) + "\n", encoding="utf-8"
        )
    live = [
        row("CLAIM", _stamp(today - timedelta(hours=3, seconds=n)), lane=f"peer{n}")
        for n in range(PEER_ROWS_PER_FILE)
    ]
    env.write_rows([*live, *own])


def _script_runner(env: Env, seen: list[str]) -> Callable[[Sequence[str]], Completed]:
    def run(argv: Sequence[str]) -> Completed:
        if argv and argv[0] == "read-ledger-host":
            done = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    f"exec({SNAPSHOT_SCRIPT!r})",
                    "ledger.md",
                    *argv[1:],
                ],
                env={
                    **os.environ,
                    "OMNI_HOME": str(env.ledger.parent),
                    "ONEX_LANE_MANIFEST": str(env.census),
                },
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            seen.append(done.stdout)
            return Completed(done.returncode, done.stdout, done.stderr)
        return env.run(argv)

    return run


def _request(env: Env) -> ModelLabStackReaperRequest:
    return env.request(ledger_snapshot_command=("read-ledger-host",), now=None)


def test_a_pass_over_a_ledger_larger_than_one_slice_reads_only_the_judged_lane(
    env: Env,
) -> None:
    """AC1: the snapshot a pass reads carries the stack lane's rows, not the 14-day window."""
    _big_ledger(env, _lease_now(env))
    seen: list[str] = []
    result = HandlerLabStackReaper(_script_runner(env, seen)).handle(_request(env))
    assert result.ok, result.line()
    assert result.projects[0].project == PROJECT
    assert result.projects[0].decision == "removed"
    payload = json.loads(seen[-1])
    texts = "".join(source["text"] for source in payload["sources"])
    assert len(texts) < READ_BOUND_BYTES, len(texts)
    assert "lane=peer1 " not in texts
    assert "lane=worker " in texts


def test_a_lane_without_a_claim_row_is_not_judged_closed_by_the_per_lane_read(
    env: Env,
) -> None:
    _lease_now(env)
    _big_ledger(env, [])
    seen: list[str] = []
    HandlerLabStackReaper(_script_runner(env, seen)).handle(_request(env))
    assert not env.downs
    assert PROJECT in env.projects


def test_the_incomplete_store_refusal_survives_the_per_lane_read(env: Env) -> None:
    rolled = datetime.now(UTC) - timedelta(days=1)
    env.write_rows(
        [
            f'<!-- ledger-roll: {{"archive": "archive/ledger_{rolled:%Y-%m-%d}-split.md", '
            f'"rolled_at": "{_stamp(rolled)}"}} -->',
            *_lease_now(env),
        ]
    )
    seen: list[str] = []
    result = HandlerLabStackReaper(_script_runner(env, seen)).handle(_request(env))
    assert not result.ok
    assert result.decision == "refused"
    assert not env.downs
    assert PROJECT in env.projects
