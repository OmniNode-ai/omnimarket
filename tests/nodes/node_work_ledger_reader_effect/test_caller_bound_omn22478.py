# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22478 AC20: the reader takes its caller's bound and ends just before it.

Each test is the caller: it runs ``python -m`` with a bound and kills the reader at that bound
(``subprocess.run(timeout=...)``). A reader that does not end by itself raises
``TimeoutExpired`` here, which is a caller left with no answer.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[3] / "src"
BOUND_S = 12
BOUND_ENV = "ONEX_LEDGER_READER_TIMEOUT_S"

NEVER_ANSWERS = """
import os, sys, time
from pathlib import Path
Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(120)
"""

ANSWERS = """
import json, sys
from datetime import UTC, datetime
request = json.loads(sys.stdin.read())
print(json.dumps({"correlation_id": request["correlation_id"], "status": "ok",
    "lines": ["one row"], "matched": 1,
    "watermark": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}))
"""


def read(
    tmp_path: Path,
    route: str,
    *args: str,
    bound_env: int | None = None,
    overlay: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """One reader run under a caller that waits BOUND_S seconds and then kills it."""
    (tmp_path / "route.py").write_text(route, encoding="utf-8")
    declared = tmp_path / "overlay.yaml"
    declared.write_text(
        "moved_readers: [inbox]\n"
        "max_watermark_age_seconds: 900\n"
        "page_size: 200\n"
        "max_pages: 50\n"
        "route: {kind: command, command_env: PLANTED_ROUTE, timeout_seconds: 120}\n"
        "parity: {receipt_lane: work-ledger-parity, window_hours: 48}\n"
        "events: {journal_env: ONEX_LEDGER_READER_JOURNAL}\n",
        encoding="utf-8",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(
            ("ONEX_SETTINGS_STORE", "ONEX_SKILL_OVERLAY", "ONEX_LEDGER")
        )
    }
    env["PYTHONPATH"] = str(SRC)
    env["ONEX_LEDGER_READER_OVERLAY"] = str(overlay or declared)
    env["ONEX_LEDGER_READER_JOURNAL"] = str(tmp_path / "journal.jsonl")
    env["PLANTED_ROUTE"] = shlex.join(
        [sys.executable, str(tmp_path / "route.py"), str(tmp_path / "route.pid")]
    )
    if bound_env is not None:
        env[BOUND_ENV] = str(bound_env)
    try:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "omnimarket.nodes.node_work_ledger_reader_effect",
                "--reader",
                "inbox",
                "--query",
                "inbox",
                "--lane",
                "some-lane",
                *args,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=BOUND_S,
            check=False,
        )
    finally:
        pid = tmp_path / "route.pid"
        if pid.exists():
            with contextlib.suppress(ProcessLookupError, ValueError):
                os.kill(int(pid.read_text()), signal.SIGKILL)


def summary(done: subprocess.CompletedProcess[str]) -> dict[str, str]:
    """The cells of the one ``READER`` line on stderr."""
    lines = [x for x in done.stderr.splitlines() if x.startswith("READER ")]
    assert len(lines) == 1, done.stderr
    return dict(cell.split("=", 1) for cell in lines[0].split()[1:])


def stage_times(cells: dict[str, str]) -> dict[str, float]:
    return {
        name: float(seconds)
        for name, seconds in (x.split(":") for x in cells["stages"].split(","))
    }


def test_a_read_that_never_answers_ends_before_the_bound_and_names_the_stage(
    tmp_path: Path,
) -> None:
    done = read(tmp_path, NEVER_ANSWERS, bound_env=BOUND_S)

    cells = summary(done)
    assert done.returncode == 69
    assert done.stdout == ""
    assert cells["reader"] == "inbox"
    assert cells["status"] == "unreadable"
    assert cells["source"] == "none"
    assert cells["reason"] == "caller-bound"
    assert cells["stage"] == "read"
    times = stage_times(cells)
    assert {"start", "overlay", "route", "read"} <= set(times)
    assert times["read"] > 0
    assert sum(times.values()) < BOUND_S


def test_the_bound_is_also_named_on_the_command_line(tmp_path: Path) -> None:
    done = read(tmp_path, NEVER_ANSWERS, "--caller-bound-seconds", str(BOUND_S))

    assert done.returncode == 69
    assert summary(done)["stage"] == "read"


def test_a_read_cut_at_the_bound_emits_the_refused_event(tmp_path: Path) -> None:
    read(tmp_path, NEVER_ANSWERS, bound_env=BOUND_S)

    events = (tmp_path / "journal.jsonl").read_text().splitlines()
    assert len(events) == 1
    event = json.loads(events[0])
    assert event["kind"] == "refused"
    assert event["status"] == "unreadable"
    assert event["reason"] == "caller-bound-at-read"


def test_an_overlay_that_never_loads_is_named_as_its_stage(tmp_path: Path) -> None:
    stuck = tmp_path / "stuck-overlay.yaml"
    os.mkfifo(stuck)

    done = read(tmp_path, NEVER_ANSWERS, bound_env=BOUND_S, overlay=stuck)

    assert done.returncode == 69
    assert summary(done)["stage"] == "overlay"
    assert summary(done)["reason"] == "caller-bound"


def test_an_answer_inside_the_bound_is_printed_with_its_stage_times(
    tmp_path: Path,
) -> None:
    done = read(tmp_path, ANSWERS, bound_env=BOUND_S)

    cells = summary(done)
    assert done.returncode == 0, done.stderr
    assert done.stdout == "one row\n"
    assert cells["reason"] == "node-answered-fresh"
    assert "stage" not in cells
    assert {"start", "overlay", "route", "read"} <= set(stage_times(cells))


def test_with_no_bound_the_summary_line_is_unchanged(tmp_path: Path) -> None:
    done = read(tmp_path, ANSWERS)

    assert done.returncode == 0, done.stderr
    assert "stages" not in summary(done)
