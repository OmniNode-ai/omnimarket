# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27273: a reader process whose caller has exited ends with exit 69.

The reader runs ``python -m`` against a command route that never answers. A supervisor starts a
caller, the caller starts the reader, and the supervisor kills the caller. On Linux the supervisor
is a child subreaper, so it inherits the reader and reads its exit status; elsewhere it only reads
that the reader is gone.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[3] / "src"

NEVER_ANSWERS = """
import os, sys, time
from pathlib import Path
Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(120)
"""

CALLER = """
import subprocess, sys, time
from pathlib import Path
reader = subprocess.Popen(
    [sys.executable, "-m", "omnimarket.nodes.node_work_ledger_reader_effect",
     "--reader", "inbox", "--query", "inbox", "--lane", "some-lane"],
    stdout=subprocess.DEVNULL, stderr=open(sys.argv[2], "w"))
Path(sys.argv[1]).write_text(str(reader.pid))
time.sleep(120)
"""

SUPERVISOR = """
import ctypes, json, os, signal, subprocess, sys, time
from pathlib import Path

work, kill_caller, wait_s = Path(sys.argv[1]), sys.argv[2] == "kill", float(sys.argv[3])
linux = sys.platform == "linux"
if linux:
    ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER

def number(path):
    text = path.read_text() if path.exists() else ""
    return int(text) if text else None

def ended(pid):
    if linux:
        done, status = os.waitpid(pid, os.WNOHANG)
        return (True, os.waitstatus_to_exitcode(status)) if done else (False, None)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return (True, None)
    return (False, None)

caller = subprocess.Popen(
    [sys.executable, str(work / "caller.py"), str(work / "reader.pid"), str(work / "reader.err")])
reader, done = None, False
try:
    limit = time.monotonic() + 60
    while number(work / "route.pid") is None or number(work / "reader.pid") is None:
        if time.monotonic() > limit:
            sys.exit("the reader never reached its route")
        time.sleep(0.05)
    reader = number(work / "reader.pid")
    if kill_caller:
        caller.kill()
        caller.wait()
    done, code = False, None
    limit = time.monotonic() + wait_s
    while not done and time.monotonic() < limit:
        if kill_caller:
            done, code = ended(reader)
        else:
            os.kill(reader, 0)  # raises when the reader has gone
            done = linux and "State:\\tZ" in Path(f"/proc/{reader}/status").read_text()
        time.sleep(0.05)
    print(json.dumps({"ended": done, "code": code}))
finally:
    reaped = kill_caller and reader is not None and done
    for pid in (None if reaped else number(work / "reader.pid"), number(work / "route.pid")):
        if pid is not None:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    caller.kill()
    caller.wait()
"""


def supervise(tmp_path: Path, mode: str, wait_s: float) -> dict[str, object]:
    for name, text in (
        ("route.py", NEVER_ANSWERS),
        ("caller.py", CALLER),
        ("supervisor.py", SUPERVISOR),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "moved_readers: [inbox]\n"
        "max_watermark_age_seconds: 900\n"
        "page_size: 200\n"
        "max_pages: 50\n"
        "rows_lines_only: false\n"
        "route: {kind: command, command_env: NEVER_ANSWERING_ROUTE, timeout_seconds: 120}\n"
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
    env["ONEX_LEDGER_READER_OVERLAY"] = str(overlay)
    env["NEVER_ANSWERING_ROUTE"] = shlex.join(
        [sys.executable, str(tmp_path / "route.py"), str(tmp_path / "route.pid")]
    )
    done = subprocess.run(
        [
            sys.executable,
            str(tmp_path / "supervisor.py"),
            str(tmp_path),
            mode,
            str(wait_s),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=100,
        check=False,
    )
    err = tmp_path / "reader.err"
    assert done.returncode == 0, done.stderr + (err.read_text() if err.exists() else "")
    answer: dict[str, object] = json.loads(done.stdout)
    return answer


def test_reader_ends_with_its_caller(tmp_path: Path) -> None:
    answer = supervise(tmp_path, "kill", 10.0)

    assert answer["ended"] is True, "the reader outlived its caller by 10 s"
    if sys.platform == "linux":
        assert answer["code"] == 69
    assert "reason=caller-gone" in (tmp_path / "reader.err").read_text()


def test_reader_ends_with_its_caller_and_not_before(tmp_path: Path) -> None:
    answer = supervise(tmp_path, "keep", 4.0)

    assert answer["ended"] is False
