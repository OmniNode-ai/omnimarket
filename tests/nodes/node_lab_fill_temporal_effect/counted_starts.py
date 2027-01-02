# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One queue-place pass over twenty invented jobs, in a process of its own, with a counting placer.

``python -m tests.nodes.node_lab_fill_temporal_effect.counted_starts MODE ROOT``

The placer is a real child process that writes down how it was started and starts nothing. ``MODE`` says
what the look does in this pass. Everything outside the step is stood in for by ``start_look_pass``.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    handler_start_look as look_module,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue

from .start_look_pass import NOW, ON, Pass

#: The process starter as imported, so the counting placer is a real process.
REAL_POPEN = subprocess.Popen
#: Exit codes of the counting placer, by lane: no host and a refusal among the placed.
PLACER_EXITS = {"q-05": 75, "q-11": 70, "q-16": 75}
#: The job the planted wrong versions act on.
PLANTED_LANE = "q-07"
_PLACER = """\
import json, os, sys
argv = sys.argv
lane = argv[argv.index("--lane") + 1]
with open(argv[argv.index("--task-file") + 1], "rb") as task:
    text = task.read().decode()
seen = {"lane": lane, "argv": argv, "env": dict(os.environ), "text": text}
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "starts.jsonl"), "a") as out:
    out.write(json.dumps(seen) + "\\n")
sys.exit(EXITS.get(lane, 0))
"""


def _quoted(labels: list[str]) -> str:
    return "".join(f"> - [ ] {label} -- falsifier: `t`\n" for label in labels)


def jobs() -> tuple[dict[str, str], dict[str, str]]:
    """Twenty invented briefs and the pull requests two of them continue.

    The intake checks a claim against the brief's ``ticket-criteria:`` block, which ``Pass`` writes with AC1 to
    AC3. The look judges it against the quoted ``ticket-text:``, so an unknown label here is one the quoted
    ticket no longer lists.
    """
    plain = ["AC1: invented one", "AC2: invented two", "AC3: invented three"]
    doubled = ["AC1: invented one", "AC1: invented other words", "AC2: invented two"]
    briefs: dict[str, str] = {}
    prs: dict[str, str] = {}
    for number in range(1, 21):
        lane = f"q-{number:02d}"
        proves, extra, criteria = "AC1", "", plain
        if number in (5, 9, 14):
            proves, criteria = "AC1, AC3", plain[:2]
        elif number in (7, 16):
            criteria = doubled
        elif number in (11, 18):
            proves, extra, criteria = "AC1, AC3", "appends-criterion: AC3\n", plain[:2]
        elif number in (13, 15, 17):
            criteria = []
        elif number in (19, 20):
            prs[lane] = f"omnimarket#{number}"
        brief = f"Lane kind: ticket\nproves: {proves}\n{extra}invented work {number}\n"
        if criteria:
            head = f"ticket-text: OMN-{number} read=2026-12-24T11:00:00Z\n"
            brief += head + _quoted(criteria)
        briefs[lane] = brief
    return briefs, prs


def _break(patch: pytest.MonkeyPatch, mode: str) -> None:
    """Put the one fault of ``mode`` inside the look."""
    handle = look_module.HandlerStartLook.handle
    seen = look_module.StartLookRun.seen

    def raises(*_: object) -> None:
        raise RuntimeError("planted: the look raises")

    def hangs(*_: object) -> None:
        threading.Event().wait()

    def slow(self: Any, request: Any) -> Any:
        time.sleep(0.05)
        return handle(self, request)

    def twice(self: Any, line: Any, task: Path) -> None:
        seen(self, line, task)
        seen(self, line, task)

    def rewrites(self: Any, line: Any, task: Path) -> None:
        seen(self, line, task)
        if line.lane == PLANTED_LANE:
            task.write_bytes(task.read_bytes() + b"changed by the look\n")

    if mode == "raises":
        patch.setattr(look_module.HandlerStartLook, "handle", raises)
    elif mode == "hangs":
        patch.setattr(look_module.HandlerStartLook, "handle", hangs)
    elif mode == "slow":
        patch.setattr(look_module.HandlerStartLook, "handle", slow)
    elif mode == "twice":
        patch.setattr(look_module.StartLookRun, "seen", twice)
    elif mode == "planted-text":
        patch.setattr(look_module.StartLookRun, "seen", rewrites)
    elif mode == "missing-module":
        patch.setitem(sys.modules, look_module.__name__, None)
    elif mode == "without":
        patch.setattr(fill, "start_look", lambda *_: None)


def _plant_in_placer(patch: pytest.MonkeyPatch, mode: str, clock: list[Any]) -> None:
    """A wrong version in which the look holds, delays or drops one start."""
    built = fill.runner_placer

    def planted(*args: Any) -> Callable[[Any], Any]:
        place = built(*args)
        held: list[Any] = []

        def one(line: Any) -> Any:
            if line.lane == PLANTED_LANE and mode == "planted-drop":
                return 0, ""
            if line.lane == PLANTED_LANE and mode == "planted-late":
                held.append(line)
                return 0, ""
            if line.lane == PLANTED_LANE and mode == "planted-past-deadline":
                clock[0] += timedelta(hours=2)
            answer = place(line)
            if held:
                place(held.pop())
            return answer

        return one

    patch.setattr(fill, "runner_placer", planted)
    if mode == "planted-past-deadline":
        patch.setattr(fill, "start_until", lambda *_, **__: NOW + timedelta(hours=1))


def run_pass(mode: str, root: Path) -> dict[str, Any]:
    """Load and place the twenty jobs once; what the step left behind, without the placer's own log."""
    patch = pytest.MonkeyPatch()
    # The intake reads the umbrella tickets from the environment; the package's conftest sets the same ones.
    patch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-17427,OMN-19998,OMN-20655,OMN-22478")
    briefs, prs = jobs()
    setting: dict[str, object] | None = dict(ON)
    if mode == "off":
        setting = None
    elif mode == "slow":
        setting = {**ON, "max_look_milliseconds": 1}
    elif mode == "file-full":
        setting = {**ON, "max_rows_file_bytes": 1}
    elif mode == "file-partial":
        setting = {**ON, "max_rows_file_bytes": 5000}
    run = Pass(patch, root, setting=setting, briefs=briefs, prs=prs)
    patch.setattr(fill.subprocess, "Popen", REAL_POPEN)
    placer = root / "counting_placer.py"
    placer.write_text(f"EXITS = {PLACER_EXITS!r}\n{_PLACER}", encoding="utf-8")
    patch.setattr(
        fill,
        "placement_settings",
        lambda _queue: lane_queue.ModelLaneQueueSettings(
            max_running_lanes=99,
            runner=str(placer),
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        ),
    )
    run.config["launch_prefix"] = []
    run.config["runner_python"] = sys.executable
    if mode == "unwritable":
        (Path(run.config["task_dir"]) / "start-look.jsonl").mkdir(parents=True)
    _break(patch, mode)
    clock = [NOW]
    if mode in ("planted-drop", "planted-late", "planted-past-deadline"):
        _plant_in_placer(patch, mode, clock)
    patch.setattr(sys, "stdin", io.StringIO(run.plan))
    answer = fill._answer(
        argparse.Namespace(verb="queue-place", registry_root=str(root)),
        run.config,
        run.queue,
        {"PATH": "/usr/bin", "INVENTED": "1"},
        lambda: clock[0],
    )
    # The step ends without waiting for a look. Waiting here makes the rows of a working look repeatable;
    # "hangs" and "exit-at-once" end as the step ends.
    if mode not in ("hangs", "exit-at-once"):
        run.join()
    return {
        "answer": json.loads(answer),
        "queue": run.queue.rows(),
        "ledger": [row.split(" | ", 1)[-1] for row in run.rows],
    }


def main(argv: list[str]) -> int:
    mode, root = argv
    left = run_pass(mode, Path(root))
    sys.stdout.write(json.dumps(left, default=str) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
