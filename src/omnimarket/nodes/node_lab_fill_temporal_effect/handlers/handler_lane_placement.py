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

from pydantic import ValidationError

from omnimarket.handlers.rsd_version import load_rsd_settings
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import unfenced
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    NO_PR,
    ModelLaneQueueLine,
    ModelLaneQueueSettings,
    task_text,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_allows_line import (
    ModelQueueAllowedAct,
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


#: The lines of the rule block a queued order carries.
_RULE_LINE = ("SHELL RULE:", "SECRET RULE:")
_SCOPE_FLAG = "--out-of-scope"


def _in_brief(text: str, lane: str, act: str) -> str:
    """``text`` with the exception directly after its rule block, or at its end when it carries none (OMN-22990)."""
    exception = (
        f"ONE EXCEPTION, from queued order {lane}: {act}. It is the one exception to the rule block and to the "
        "standing rules, for that act on that target only; every other rule stands."
    )
    own = set(unfenced(text).splitlines())
    lines = text.split("\n")
    rules = [
        at
        for at, line in enumerate(lines)
        if line.startswith(_RULE_LINE) and line in own
    ]
    lines.insert(rules[-1] + 1 if rules else len(lines), exception)
    return "\n".join(lines)


def _in_scope(flags: Sequence[str], lane: str, act: str) -> list[str]:
    """The exception on its own line under the scope list, which the runner writes into section 3a.7."""
    under = (
        f"\nONE EXCEPTION to this list and to the standing rules, from queued order {lane}: {act}. "
        "Nothing else on the list is excepted."
    )
    out = list(flags)
    for at, flag in enumerate(flags):
        joined = flag.startswith(f"{_SCOPE_FLAG}=")
        if joined or (at and flags[at - 1] == _SCOPE_FLAG):
            out[at] = flag + under
    return out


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
            text = task_text(line, datetime.now(UTC), rsd)
            flags: Sequence[str] = settings.place_flags
            # A line that does not read, one the load never saw included, grants nothing.
            with suppress(ValidationError):
                if act := ModelQueueAllowedAct.model_validate(line.brief).act:
                    text = _in_brief(text, line.lane, act)
                    flags = _in_scope(flags, line.lane, act)
            task.write_text(text, encoding="utf-8")
            if look is not None:
                with suppress(Exception):
                    look.seen(line, task)
            argv = place_argv(
                [str(part) for part in config["launch_prefix"]],
                str(config["runner_python"]),
                settings.runner,
                line,
                str(task),
                flags,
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
