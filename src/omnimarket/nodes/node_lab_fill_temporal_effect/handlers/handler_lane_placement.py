# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The placement of one leased line as its own process, its text shown to the look first (OMN-28621)."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.handlers.rsd_version import load_rsd_settings
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    NO_PR,
    ModelLaneQueueLine,
    ModelLaneQueueSettings,
    task_text,
)


def place_argv(
    launch_prefix: Sequence[str],
    python: str,
    runner: str,
    line: ModelLaneQueueLine,
    task_file: str,
    place_flags: Sequence[str],
) -> list[str]:
    """The remote-lane runner's ``place`` command for one line.

    The runner answers once the lane is started, not once its host has reported (OMN-27840): a later plan reads the
    report (a CLAIM, a no-host or refusal STATUS row), and reopens a line with none as never started. The flag wins over
    a stored ``--placement-wait-s``.
    """
    argv = [
        *launch_prefix,
        python,
        runner,
        "place",
        "--lane",
        line.lane,
        "--ticket",
        line.ticket,
        "--repo",
        line.repo,
        "--host",
        line.host,
        "--task-file",
        task_file,
        "--model",
        line.model.partition(":")[0],
        "--start-arg=--no-placement-wait",
        *place_flags,
    ]
    if line.pr != NO_PR:
        argv += [
            "--continues-pr",
            line.pr,
            "--start-arg=--pr",
            f"--start-arg={line.pr}",
        ]
    return argv


class HandlerLanePlacement:
    """The launch step's placer, built once a pass."""

    def handle(
        self,
        config: Mapping[str, Any],
        settings: ModelLaneQueueSettings,
        environ: Mapping[str, str],
        look: Any = None,
    ) -> Callable[[ModelLaneQueueLine], tuple[int, str] | None]:
        """Place one line as its own process, its output in a file: a worker that stops does not cut a placement in half."""
        task_dir = Path(str(config["task_dir"]))
        (task_dir / "tmp").mkdir(parents=True, exist_ok=True)
        env = {**environ, **{k: str(v) for k, v in config["place_environment"].items()}}
        # Read before any line is started: a settings store that does not answer refuses the pass, not a started line.
        rsd = load_rsd_settings(environ)

        def place(line: ModelLaneQueueLine) -> tuple[int, str] | None:
            task = task_dir / f"task-{line.lane}.txt"
            answer = task_dir / f"place-{line.lane}.out"
            task.write_text(task_text(line, datetime.now(UTC), rsd), encoding="utf-8")
            if look is not None:
                with suppress(Exception):
                    look.seen(line, task)
            argv = place_argv(
                [str(part) for part in config["launch_prefix"]],
                str(config["runner_python"]),
                settings.runner,
                line,
                str(task),
                settings.place_flags,
            )
            with answer.open("wb") as out:
                child = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    env=env,
                    start_new_session=True,
                )
            try:
                code = child.wait(timeout=int(config["place_timeout_seconds"]))
            except subprocess.TimeoutExpired:
                return None
            return code, answer.read_text(encoding="utf-8", errors="replace")

        return place


__all__ = ["HandlerLanePlacement", "place_argv"]
