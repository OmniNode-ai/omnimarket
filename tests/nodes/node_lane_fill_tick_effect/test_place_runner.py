# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pod places the runner where the stored row names it, whatever plugin version the row carries (OMN-28006).

The two rows are recorded: the one the queue's store held when the pod's manifest was written (the registry copy of the plugin repository),
and the one a host fill reads now (a plugin cache copy that carries the plugin version). A third, newer version is the
case the change exists for. Every test runs ``main``, the prepare step's own entry, with the store replaced by an in-memory one.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    SETTINGS_KEY,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_place_runner import (
    RUNNER_TAIL,
    RunnerPlacementError,
    main,
    place_runner,
    plugin_root,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)
TAIL = str(RUNNER_TAIL)
#: Recorded settings rows (runner only; the home directory is a stand-in for the lab host's).
OLDER_ROW = f"/data/omninode/registry/omniclaude/plugins/omni/{TAIL}"
CURRENT_ROW = f"/srv/lab/.claude/plugins/cache/vendor/omni/0.4.584/{TAIL}"
NEWER_ROW = f"/srv/lab/.claude/plugins/cache/vendor/omni/0.4.585/{TAIL}"


def _store(runner: str) -> InMemoryFloorStateStore:
    store = InMemoryFloorStateStore()
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: T0, lease_ttl_seconds=600
    )
    queue.put_document(
        SETTINGS_KEY,
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=40,
            runner=runner,
            place_flags=("--flag",),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json(),
    )
    return store


def _image(tmp_path: Path) -> Path:
    source = tmp_path / "image" / "plugins" / "omni"
    (source / RUNNER_TAIL).parent.mkdir(parents=True)
    (source / RUNNER_TAIL).write_text("print('runner')\n")
    (source / "src").mkdir()
    (source / "src" / "sibling.py").write_text("X = 1\n")
    return source


def _run(
    runner: str, source: Path, mounts: list[str], capsys: pytest.CaptureFixture[str]
) -> tuple[int, str]:
    argv = ["--source", str(source)]
    for mount in mounts:
        argv += ["--mount-root", mount]
    code = main(argv, store=_store(runner), environ={}, now=T0)
    return code, capsys.readouterr().out


@pytest.mark.parametrize("row", [OLDER_ROW, CURRENT_ROW, NEWER_ROW])
def test_the_runner_lands_at_the_path_each_stored_row_names(
    row: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mount = tmp_path / "mount"
    mount.mkdir()
    # The row names an absolute lab path; the pod mounts a volume at its root, here a directory the test owns.
    stored = str(mount / row.lstrip("/"))
    code, out = _run(stored, _image(tmp_path), [str(mount)], capsys)
    assert code == 0
    assert out.startswith("RUNNER PLACED ")
    assert Path(stored).read_text() == "print('runner')\n"
    # The whole plugin tree is there, not only the runner: the runner imports its siblings by its own plugin root.
    assert (Path(plugin_root(stored)) / "src" / "sibling.py").is_file()


def test_a_plugin_version_change_in_the_row_moves_the_runner_with_no_other_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mount = tmp_path / "mount"
    mount.mkdir()
    source = _image(tmp_path)
    first = str(mount / CURRENT_ROW.lstrip("/"))
    second = str(mount / NEWER_ROW.lstrip("/"))
    assert _run(first, source, [str(mount)], capsys)[0] == 0
    assert _run(second, source, [str(mount)], capsys)[0] == 0
    assert Path(first).is_file()
    assert Path(second).is_file()


def test_the_plugin_root_is_the_row_less_the_runners_place_in_the_tree() -> None:
    assert plugin_root(CURRENT_ROW) == PurePosixPath(
        "/srv/lab/.claude/plugins/cache/vendor/omni/0.4.584"
    )
    assert plugin_root(OLDER_ROW) == PurePosixPath(
        "/data/omninode/registry/omniclaude/plugins/omni"
    )


@pytest.mark.parametrize(
    "runner",
    [
        "/srv/lab/.claude/plugins/cache/vendor/omni/0.4.584/scripts/other.py",
        f"/srv/lab/../etc/{TAIL}",
        f"/{TAIL}",
    ],
)
def test_a_path_that_is_not_the_runner_inside_a_plugin_tree_is_refused(
    runner: str,
) -> None:
    with pytest.raises(RunnerPlacementError):
        plugin_root(runner)


def test_a_row_outside_every_mounted_root_is_refused_and_nothing_is_copied(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mount = tmp_path / "mount"
    mount.mkdir()
    elsewhere = tmp_path / "elsewhere" / "omni" / "1.0.0"
    code, out = _run(str(elsewhere / TAIL), _image(tmp_path), [str(mount)], capsys)
    assert code == 78
    assert out.startswith("RUNNER REFUSED runner-unservable: ")
    assert not elsewhere.exists()


def test_an_image_without_the_runner_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mount = tmp_path / "mount"
    mount.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    code, out = _run(str(mount / CURRENT_ROW.lstrip("/")), empty, [str(mount)], capsys)
    assert code == 78
    assert "runner-source" in out


def test_a_store_with_no_settings_ends_the_step_before_any_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["--source", str(_image(tmp_path)), "--mount-root", str(tmp_path)],
        store=InMemoryFloorStateStore(),
        environ={},
        now=T0,
    )
    assert code == 69
    assert capsys.readouterr().out.startswith("RUNNER REFUSED settings-unavailable: ")


def test_placing_twice_is_the_same_as_placing_once(tmp_path: Path) -> None:
    mount = tmp_path / "mount"
    mount.mkdir()
    runner = str(mount / CURRENT_ROW.lstrip("/"))
    source = _image(tmp_path)
    mounts = [PurePosixPath(mount)]
    assert place_runner(runner, source, mounts) == place_runner(runner, source, mounts)
