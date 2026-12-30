# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab proof reader and the cited change reader answer only from a folder's own checkout (OMN-28773).

A folder without its own Git data inside another checkout makes git answer with that checkout's history, and a
local branch named ``origin/dev`` passes for a missing remote branch. Both are "not read".
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    GitCloneMergeSubjects,
    unread_listed_clones,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    containments_of,
    merged_changes_of,
    merged_states_of,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    load_scope_overlay,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelMergedChange,
)
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    TICKET,
    Linear,
    World,
    _git,
    assert_held,
)
from tests.nodes.node_sprint_closer_effect.test_sprint_closer_lab_reading import (
    DESCRIPTION,
    reading,
    rows,
    run,
)
from tests.nodes.node_sprint_closer_effect.test_sprint_closer_running_proof import (
    _inside_parent_repository,
    _ruling,
)

pytestmark = pytest.mark.unit

NAME = "project-2"


def _parent_names_the_ticket(world: World) -> None:
    """The repository around the listed folders has a merge naming the ticket."""
    _git(world.home, "commit", "-q", "--allow-empty", "-m", f"{TICKET}: outer (#7)")
    _git(world.home, "update-ref", "refs/remotes/origin/dev", "HEAD")


def _plain_folder(folder: Path) -> None:
    shutil.rmtree(folder)
    folder.mkdir()


def _local_branch_only(folder: Path) -> None:
    """The remote branch is gone and a local branch carries its name."""
    _git(folder, "update-ref", "refs/heads/origin/dev", "refs/remotes/origin/dev")
    _git(folder, "update-ref", "-d", "refs/remotes/origin/dev")


@pytest.mark.parametrize("broken", [_plain_folder, _local_branch_only])
def test_outer_checkout_is_not_read_by_either_reader(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    broken: Callable[[Path], None],
) -> None:
    world = _inside_parent_repository(tmp_path, monkeypatch)
    _parent_names_the_ticket(world)
    broken(world.home / NAME)
    overlay = load_scope_overlay(world.scope_path)

    assert NAME not in GitCloneMergeSubjects(world.home, overlay).subjects()

    assert merged_changes_of(TICKET, (), world.home, overlay) is None
    sources = world.sources(Linear())
    assert unread_listed_clones(sources.closeout, overlay) == (NAME,)

    ruling = _ruling(world)
    assert not ruling.may_close
    assert f"not read: the merges of {NAME} were not read" in ruling.missing


def test_outer_checkout_is_not_read_for_containment_or_merged_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _inside_parent_repository(tmp_path, monkeypatch)
    _parent_names_the_ticket(world)
    _plain_folder(world.home / NAME)
    overlay = load_scope_overlay(world.scope_path)
    outer = _git(world.home, "rev-parse", "HEAD").strip()
    change = ModelMergedChange(repository=NAME, name=f"{NAME}#7", commit=outer)

    (contained,) = containments_of([(NAME, outer)], [change], world.home, overlay)
    assert contained.contained is None
    (state,) = merged_states_of([(NAME, outer)], [change], world.home, overlay)
    assert state.merged is None


def test_outer_checkout_is_not_read_and_the_lab_hold_names_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch)
    _local_branch_only(world.clone)

    outcome, linear = run(world, rows(reading(world)), description=DESCRIPTION)

    assert_held(
        outcome,
        linear,
        f"merged changes could not be read (not read: {world.clone.name})",
    )


@pytest.mark.parametrize("shape", ["clone", "linked worktree", "bare mirror"])
def test_own_checkout_reads_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    world = _inside_parent_repository(tmp_path, monkeypatch)
    real = tmp_path / "real"
    if shape == "linked worktree":
        world.clone.rename(real)
        _git(real, "worktree", "add", "-q", "--detach", str(world.clone))
        assert (world.clone / ".git").is_file()
    elif shape == "bare mirror":
        world.clone.rename(real)
        _git(tmp_path, "clone", "-q", "--bare", str(real), str(world.clone))
        _git(world.clone, "update-ref", "refs/remotes/origin/dev", world.sha)
    overlay = load_scope_overlay(world.scope_path)
    name = world.clone.name

    assert set(GitCloneMergeSubjects(world.home, overlay).subjects()) == {
        r.name for r in overlay.pr_repositories
    }
    changes = merged_changes_of(TICKET, (), world.home, overlay)
    assert changes is not None
    assert [(c.repository, c.commit) for c in changes] == [(name, world.sha)]
    (contained,) = containments_of([(name, world.sha)], changes, world.home, overlay)
    assert contained.contained is True
    (state,) = merged_states_of([(name, world.sha)], changes, world.home, overlay)
    assert state.merged is True
    ruling = _ruling(world)
    assert ruling.may_close, ruling.missing
