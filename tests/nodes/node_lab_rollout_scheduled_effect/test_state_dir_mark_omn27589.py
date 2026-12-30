# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A branch deploy or release only takes a state directory the scheduled rollout has marked (OMN-27589).

The roll lock and the branch pin are files in the state directory, so a deploy given another directory than the
scheduled unit's sees neither: the scheduled tick rolls over the branch tag while the deploy applies.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_tick,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    roll_lock,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_branch_deploy import (
    EXIT_OK,
    EXIT_REFUSED,
    run,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    ROLL_LOCK_FILE,
)
from tests.nodes.node_lab_rollout_scheduled_effect.test_lab_branch_deploy import (
    SHA,
    FakeLab,
    _store,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 24, 4, 0, tzinfo=UTC)


def _run(verb: str, state: Path, lab: FakeLab) -> tuple[int, object]:
    return run(
        verb,
        environ=_store(),
        registry_root=Path("/registry"),
        state_dir=state,
        sha=SHA if verb == "deploy" else None,
        hold_hours=2 if verb == "deploy" else None,
        runner=lab,
        docker=lab.docker,
    )


def _scheduled_tick(state: Path) -> None:
    """The scheduled unit's own entry; unbound settings, so it runs no command."""
    runtime_lab_rollout_tick.run_once(
        environ={"PATH": "/usr/bin"}, now=NOW, state_dir=state, command_timeout_s=5
    )


@pytest.mark.parametrize("verb", ["deploy", "release"])
def test_an_unmarked_state_directory_is_refused_and_nothing_is_applied(
    tmp_path: Path, verb: str
) -> None:
    state = tmp_path / "logs"
    state.mkdir()
    (state / "last-run.json").write_text("{}", encoding="utf-8")
    lab = FakeLab()
    code, result = _run(verb, state, lab)
    assert lab.applies() == []
    assert lab.calls == []
    assert code == EXIT_REFUSED
    assert isinstance(result, str)
    assert str(state) in result
    assert "scheduled rollout" in result
    assert sorted(p.name for p in state.iterdir()) == ["last-run.json"]


@pytest.mark.parametrize("verb", ["deploy", "release"])
def test_the_directory_the_scheduled_tick_used_is_accepted(
    tmp_path: Path, verb: str
) -> None:
    state = tmp_path / "state"
    _scheduled_tick(state)
    lab = FakeLab()
    code, result = _run(verb, state, lab)
    assert code == EXIT_OK, result
    assert lab.applies()


def test_a_tick_that_finds_the_roll_lock_held_still_marks_its_directory(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    with roll_lock(state / ROLL_LOCK_FILE, 0):
        _scheduled_tick(state)
    code, result = _run("deploy", state, FakeLab())
    assert code == EXIT_OK, result


def test_a_probe_marks_nothing(tmp_path: Path) -> None:
    state = tmp_path / "state"
    runtime_lab_rollout_tick.run_once(
        environ={"PATH": "/usr/bin"},
        now=NOW,
        state_dir=state,
        command_timeout_s=5,
        probe=True,
    )
    code, _ = _run("deploy", state, FakeLab())
    assert code == EXIT_REFUSED
