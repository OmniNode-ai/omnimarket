# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass refused on the fill lock says who holds it: process, start, age and step (OMN-27592)."""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_pass_lock import (
    HandlerLabFillPassLock,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.protocol_lab_fill_effect import (
    LabFillCommandOutcome,
)
from tests.nodes.node_lane_host_pool_snapshot_effect.pool_inputs import T0

from .fakes import FakeRunner
from .test_golden_chain_lab_fill_tick import _row, _tick
from .test_runtime_lab_fill_tick import main_with, run, write_snapshot, write_unit


@dataclass
class _SecondPassRunner(FakeRunner):
    """The runner of the first pass: on its second launch a second pass starts while the first still holds the lock."""

    env: dict[str, str] | None = None
    root: Path | None = None
    second: tuple[int, str] = (0, "")

    def run(
        self, args: Sequence[str], *, env: Mapping[str, str], timeout_s: float
    ) -> LabFillCommandOutcome:
        outcome = super().run(args, env=env, timeout_s=timeout_s)
        if len(self.calls) == 2:
            assert self.env is not None
            assert self.root is not None
            code, _, err, _ = run(self.env, self.root, age_s=90)
            self.second = (code, err)
        return outcome


def test_a_refused_pass_names_the_lock_holder_process_start_and_step(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    runner = _SecondPassRunner(env=env, root=tmp_path)
    ticker, _, _ = _tick([_row(1), _row(2)], runner=runner)
    # The same wrap the runtime puts around its launcher.
    ticker._launch = HandlerLabFillPassLock().noting(ticker._launch)

    code, _, _ = main_with(env, tmp_path, ticker)

    assert code == 0
    second_code, err = runner.second
    assert second_code == 69
    assert "reason=pass-running" in err
    assert f"holder_pid={os.getpid()} " in err
    assert f"holder_started_at={T0:%Y-%m-%dT%H:%M:%SZ} " in err
    assert "holder_age_s=90 " in err
    assert "holder_step=launch:OMN-2@h1" in err


def test_a_refused_pass_says_the_holder_left_no_record(
    tmp_path: Path,
) -> None:
    """A holder of an older build writes nothing: the refusal says so and still refuses."""
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    run(env, tmp_path)
    # The brief directory's parent is where the lock lives; find the file the pass above made.
    (lock,) = tmp_path.rglob("launch.lock")
    lock.write_text("", encoding="utf-8")
    with lock.open("a", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        code, _, err, runner = run(env, tmp_path)

    assert code == 69
    assert runner.calls == []
    assert "reason=pass-running" in err
    assert "holder=unrecorded" in err
    heartbeat = json.loads((tmp_path / "state" / "last-run.json").read_text("utf-8"))
    assert "holder=unrecorded" in heartbeat["reason"]
