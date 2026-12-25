# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The loader's hourly tick (OMN-23353): golden when the clone is at the head of main, error chain for each stale clone."""

from __future__ import annotations

import faulthandler
import json
import os
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.overlay_store import (
    ModelOverlayStoreLoadBatch,
    ModelOverlayStoreLoadResult,
)
from omnimarket.nodes.node_overlay_store_load_effect import (
    runtime_overlay_store_load_tick as tick,
)
from tests.unit.nodes.node_overlay_store.support import LOADED_TOPIC

pytestmark = pytest.mark.unit

OVERLAY = """\
bus: inmemory
loaded_by: node_overlay_store_load_effect
clone_relpath: overlays
clone_branch: main
overlay_ids: [lab_hosts]
"""


def git(path: Path, *argv: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            *argv,
        ],
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _tick_deadline_does_not_outlive_its_test() -> Iterator[None]:
    """The tick arms a process-exiting deadline; a test running it in-process must disarm it."""
    yield
    faulthandler.cancel_dump_traceback_later()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A registry root whose ``overlays`` clone sits at origin/main, and the loader's own overlay found in it."""
    root = tmp_path / "omni"
    clone = root / "overlays"
    (clone / "overlays" / "node_overlay_store_load_effect").mkdir(parents=True)
    (clone / "overlays" / "node_overlay_store_load_effect" / "overlay.yaml").write_text(
        OVERLAY, encoding="utf-8"
    )
    git(clone, "init", "-q", "-b", "main")
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "x")
    git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(clone / "overlays"))
    # The resolver also reads the registry's own overlay roots from OMNI_HOME, OMNIBASE_PATH and HOME; a runner that
    # sets them (the repo-evidence job does) would hand the tick that registry's overlay, so none may reach it.
    monkeypatch.delenv("OMNI_HOME", raising=False)
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return root


def fake_run(loaded: list[str]) -> Callable[..., Any]:
    async def run(
        overlay: Any, clone: Path, ids: list[str], bootstrap: Any
    ) -> ModelOverlayStoreLoadBatch:
        loaded.extend(ids)
        head = git(clone, "rev-parse", "HEAD")
        return ModelOverlayStoreLoadBatch(
            results=tuple(
                ModelOverlayStoreLoadResult(
                    overlay_id=i,
                    digest="d" * 64,
                    source_ref=f"{i}@{head}",
                    topic=LOADED_TOPIC,
                    loaded_at=datetime(2026, 11, 9, tzinfo=UTC),
                )
                for i in ids
            )
        )

    return run


def last_run(state: Path) -> dict[str, Any]:
    return json.loads((state / "last-run.json").read_text(encoding="utf-8"))


def test_golden_a_clone_at_the_head_of_main_loads_every_named_overlay(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded: list[str] = []
    monkeypatch.setattr(tick, "_run", fake_run(loaded))
    state = tmp_path / "state"
    assert tick.main(["--omni-home", str(home), "--state-dir", str(state)]) == 0
    assert loaded == ["lab_hosts"]
    record = last_run(state)
    head = git(home / "overlays", "rev-parse", "HEAD")
    assert record["refused"] == ""
    assert record["loaded"][0]["source_ref"] == f"lab_hosts@{head}"


def test_error_a_clone_behind_origin_main_loads_nothing_and_says_which_head_it_holds(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clone = home / "overlays"
    git(clone, "commit", "-q", "--allow-empty", "-m", "side")
    git(clone, "checkout", "-q", "-b", "OMN-22993-h051-shutdown")
    loaded: list[str] = []
    monkeypatch.setattr(tick, "_run", fake_run(loaded))
    state = tmp_path / "state"
    code = tick.main(["--omni-home", str(home), "--state-dir", str(state)])
    assert code == tick.EXIT_STALE_CLONE
    assert loaded == []
    record = last_run(state)
    assert "not at origin/main" in record["refused"]
    assert record["head"] != record["remote_head"]
    assert record["loaded"] == []


def test_error_a_clone_with_uncommitted_changes_loads_nothing(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = (
        home
        / "overlays"
        / "overlays"
        / "node_overlay_store_load_effect"
        / "overlay.yaml"
    )
    changed.write_text(OVERLAY + "# edited\n", encoding="utf-8")
    loaded: list[str] = []
    monkeypatch.setattr(tick, "_run", fake_run(loaded))
    code = tick.main(["--omni-home", str(home), "--state-dir", str(tmp_path / "state")])
    assert code == tick.EXIT_STALE_CLONE
    assert loaded == []


def test_error_an_overlay_naming_no_clone_branch_or_ids_is_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = (
        home
        / "overlays"
        / "overlays"
        / "node_overlay_store_load_effect"
        / "overlay.yaml"
    )
    path.write_text(
        "bus: inmemory\nloaded_by: node_overlay_store_load_effect\n", encoding="utf-8"
    )
    loaded: list[str] = []
    monkeypatch.setattr(tick, "_run", fake_run(loaded))
    code = tick.main(["--omni-home", str(home), "--state-dir", str(tmp_path / "state")])
    assert code == tick.EXIT_REFUSED
    assert loaded == []


def _clone_behind_a_real_origin(home: Path, tmp_path: Path) -> Path:
    """Give the home's one clone a real origin that has moved one commit on, and a tracked file edited in place."""
    clone = next(home.iterdir())
    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(clone), str(origin)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    git(clone, "remote", "add", "origin", str(origin))
    mover = tmp_path / "mover"
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(mover)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    (moved,) = mover.glob("*/node_overlay_store_load_effect/overlay.yaml")
    moved.write_text(OVERLAY + "# merged upstream\n", encoding="utf-8")
    git(mover, "commit", "-q", "-am", "upstream")
    git(mover, "push", "-q", "origin", "HEAD:main")
    (edited,) = clone.glob("*/node_overlay_store_load_effect/overlay.yaml")
    edited.write_text(OVERLAY + "# settings-set\n", encoding="utf-8")
    return origin


def test_golden_a_clone_behind_origin_with_a_dirty_tracked_file_is_brought_to_origin_then_loads(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clone_behind_a_real_origin(home, tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "userhome"))
    loaded: list[str] = []
    monkeypatch.setattr(tick, "_run", fake_run(loaded))
    state = tmp_path / "state"
    assert tick.main(["--omni-home", str(home), "--state-dir", str(state)]) == 0
    assert loaded == ["lab_hosts"]
    clone = next(home.iterdir())
    assert git(clone, "rev-parse", "HEAD") == git(clone, "rev-parse", "origin/main")
    patches = list((tmp_path / "userhome").rglob("dirty.patch"))
    assert len(patches) == 1
    assert "# settings-set" in patches[0].read_text(encoding="utf-8")
