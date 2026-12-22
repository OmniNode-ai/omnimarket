# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Place the remote-lane runner where the queue's stored placement settings name it (OMN-28006).

    python -m omnimarket.nodes.node_lane_fill_tick_effect.runtime_place_runner \\
        --source <plugin root in the image> --mount-root <dir> [--mount-root <dir> ...] [--plugins-dir <dir>]

The settings row is the one source of the runner's path, and the host fill reads the same row, so the path names a plugin
cache copy on a lab host and carries the plugin's version (``.../omni/<version>/skills/remote-lane/scripts/onex_remote_lane.py``).
The version changes with every plugin release and the pod's image holds one copy, so the pod's prepare step reads the row and
copies the image's plugin tree to the plugin root that path names, and never to a path a manifest declared: a version change
is a new row and needs no change here. The path must sit under a directory the pod mounts for this (``--mount-root``); a path
outside every mount, or one that does not name the runner inside a plugin tree, ends the step with a typed refusal.

The row names the lab host's own plugin cache, a path under a person's home directory that no manifest should carry. With
``--plugins-dir`` the pod serves a row of that kind from its own plugin directory (the one volume it mounts, and the
``.claude/plugins`` of the pod's HOME, where the runner reads its plugin configuration): the part of the row after the
host's ``.claude/plugins`` is appended to ``--plugins-dir``. The fill's own placer rebases the same row the same way
(``served_runner``), so the host's path stays in the store alone.

Prints ``RUNNER PLACED <root>`` or ``RUNNER REFUSED <kind>: <detail>``. Exit 0: the runner is in place. Exit 69: the settings
could not be read. Exit 78: the row's path or the arguments cannot be served by this pod.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LaneQueueInputError,
    load_queue_config,
    placement_settings,
)

#: Where the runner sits inside a plugin tree; the plugin root is the runner's path less this tail.
RUNNER_TAIL = PurePosixPath("skills/remote-lane/scripts/onex_remote_lane.py")
EXIT_SETTINGS_UNAVAILABLE = 69
EXIT_UNSERVABLE = 78


class RunnerPlacementError(ValueError):
    """The stored runner path cannot be served by this pod."""


def plugin_root(runner: str) -> PurePosixPath:
    """The plugin root a runner path names: the path less the runner's place inside a plugin tree."""
    path = PurePosixPath(runner)
    tail = RUNNER_TAIL.parts
    if (
        ".." in path.parts
        or path.parts[-len(tail) :] != tail
        or len(path.parts) <= len(tail) + 1
    ):
        raise RunnerPlacementError(
            f"runner-path: {runner} does not end in {RUNNER_TAIL} under a plugin root"
        )
    return PurePosixPath(*path.parts[: -len(tail)])


def _under(path: PurePosixPath, roots: Sequence[PurePosixPath]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def served_runner(
    runner: str,
    mount_roots: Sequence[PurePosixPath],
    plugins_dir: PurePosixPath | None = None,
) -> PurePosixPath:
    """The path this pod serves the stored runner at.

    A row under a mounted root is served where it names. Any other row that sits in a host's ``.claude/plugins`` is
    rebased onto ``plugins_dir`` (when the pod declares one): the path after the host's plugin directory is kept, so the
    plugin version in the row still decides which copy runs.
    """
    path = PurePosixPath(runner)
    if _under(path, mount_roots):
        return path
    if plugins_dir is not None and ".." not in path.parts:
        parts = path.parts
        for index in range(len(parts) - 2, 0, -1):
            if parts[index] == ".claude" and parts[index + 1] == "plugins":
                rest = parts[index + 2 :]
                if rest:
                    return plugins_dir.joinpath(*rest)
    raise RunnerPlacementError(
        f"runner-path: {runner} is under none of the pod's mounted roots "
        f"({', '.join(str(root) for root in [*mount_roots, *([plugins_dir] if plugins_dir else [])])})"
    )


def place_runner(
    runner: str,
    source: Path,
    mount_roots: Sequence[PurePosixPath],
    plugins_dir: PurePosixPath | None = None,
) -> PurePosixPath:
    """Copy the plugin tree at ``source`` to the plugin root the runner path names and return that root."""
    served = served_runner(runner, mount_roots, plugins_dir)
    runner = str(served)
    root = plugin_root(runner)
    if not (source / RUNNER_TAIL).is_file():
        raise RunnerPlacementError(f"runner-source: {source} holds no {RUNNER_TAIL}")
    shutil.copytree(source, Path(root), dirs_exist_ok=True)
    if not Path(runner).is_file():
        raise RunnerPlacementError(f"runner-path: {runner} is absent after the copy")
    return root


def _refuse(kind: str, detail: str) -> str:
    return f"RUNNER REFUSED {kind}: {detail}"


def main(
    argv: Sequence[str] | None = None,
    *,
    store: ProtocolFloorStateStore | None = None,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="node_lane_fill_tick_effect.runtime_place_runner", description=__doc__
    )
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--mount-root", required=True, action="append")
    parser.add_argument(
        "--plugins-dir",
        type=PurePosixPath,
        default=None,
        help="the pod's own plugin directory: a row in a host's .claude/plugins is placed under it",
    )
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    env = dict(process_environment() if environ is None else environ)
    try:
        if store is None:
            from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue import (
                live_store,
            )

            store = live_store(env)
        config = load_queue_config(str(Path("~").expanduser()))
        queue = HandlerFloorFillWorkQueue(
            store=store,
            now=lambda: now or datetime.now(UTC),
            lease_ttl_seconds=int(config["lease_ttl_seconds"]),
        )
        runner = placement_settings(queue).runner
    except (
        ValueError,
        OSError,
        RuntimeError,
        LaneQueueInputError,
        NodeOverlayError,
    ) as exc:
        sys.stdout.write(
            _refuse("settings-unavailable", f"{type(exc).__name__}: {exc}"[:300]) + "\n"
        )
        return EXIT_SETTINGS_UNAVAILABLE
    try:
        root = place_runner(
            runner,
            args.source,
            [PurePosixPath(m) for m in args.mount_root],
            args.plugins_dir,
        )
    except (RunnerPlacementError, OSError) as exc:
        sys.stdout.write(
            _refuse("runner-unservable", f"{type(exc).__name__}: {exc}"[:300]) + "\n"
        )
        return EXIT_UNSERVABLE
    sys.stdout.write(f"RUNNER PLACED {root}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
