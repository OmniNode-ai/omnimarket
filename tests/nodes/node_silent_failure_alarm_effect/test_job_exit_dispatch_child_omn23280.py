# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The job-exit dispatch ends in a started lane under the layers the installed unit hid (OMN-23280).

From 2026-12-16 07:04Z every job-exit episode read ``dispatched=no`` with ``REMOTE-LANE-BRIEF-UNCHECKED``. Four
layers, each behind the one before: the check waited in its queue past the 120 s bound of the assembly, and
the check then refused ``stale`` on a ticket the ledger touches every minute. These stand-ins take their time and
refuse stale once; the tick starts a detached child that retries and appends its own STATUS row.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import threading
import time
from pathlib import Path

import pytest

from omnimarket.nodes.node_silent_failure_alarm_effect.handlers import job_exit_brief
from tests.helpers.fake_alarm_ledger import wait_for_child_rows
from tests.nodes.node_silent_failure_alarm_effect.test_job_exit_brief_checked_omn18603 import (
    RULES_HEAD,
    _options,
    _tick,
    _wait_for,
)

pytestmark = pytest.mark.unit

STAND_IN = """import os, sys, time
cmd = next(a for a in sys.argv[1:] if a in ("constraints", "ticket-text", "check"))
open({spawned!r}, "a").write(cmd + "\\n")
if cmd == "constraints":
    print("## 3a. Constraints\\n\\nROUTE: band=B3 score=10 dims=S2A1R1V2N1C1J1 dest=lab model=sonnet effort=high")
elif cmd == "ticket-text":
    print("ticket-text: OMN-19998 read=2026-12-06T00:00:00Z")
else:
    time.sleep({sleep})
    seen = {counter!r}
    count = int(open(seen).read()) if os.path.exists(seen) else 0
    open(seen, "w").write(str(count + 1))
    if count < {stale}:
        print("REFUSED stale: the ledger moved after the section 3a was read")
        sys.exit(3)
"""


def _stand_in_plugin(
    root: Path, spawned: Path, *, stale: int = 0, sleep: float = 0.0
) -> Path:
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "lane_rules_block.py").write_text(f"print({RULES_HEAD!r})\n")
    scripts = root / "skills" / "lane-brief" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "lane_brief.py").write_text(
        STAND_IN.format(
            spawned=str(spawned),
            counter=str(root / "check-count"),
            stale=stale,
            sleep=sleep,
        )
    )
    return root


def test_a_stale_refusal_once_still_ends_in_a_started_lane(tmp_path: Path) -> None:
    options, calls = _options(tmp_path, 1, dispatch=True)
    spawned = tmp_path / "spawned.txt"
    options = options.model_copy(
        update={"lane_brief_root": _stand_in_plugin(tmp_path / "p3", spawned, stale=1)}
    )
    _tick(options)
    assert len(_wait_for(calls, 1)) == 1


def test_the_child_appends_its_own_dispatched_yes_row(
    tmp_path: Path, child_ledger_file: Path
) -> None:
    options, calls = _options(tmp_path, 1, dispatch=True)
    spawned = tmp_path / "spawned.txt"
    options = options.model_copy(
        update={"lane_brief_root": _stand_in_plugin(tmp_path / "p4", spawned, stale=1)}
    )
    rows = _tick(options)
    assert [r for r in rows if "| STATUS |" in r and "dispatched=" in r] == []
    _wait_for(calls, 1)
    row = wait_for_child_rows(child_ledger_file)
    assert "| STATUS |" in row
    assert "dispatched=yes" in row
    assert "episode=ep-" in row


def test_the_stand_in_ledger_creates_no_file_before_it_has_the_row(
    child_ledger_file: Path,
) -> None:
    command = shlex.split(os.environ["ONEX_WORK_LEDGER_COMMAND"])
    with subprocess.Popen(command, stdin=subprocess.PIPE, text=True) as stand_in:
        # The row is held back: a stand-in that opens its file first leaves it there, empty.
        deadline = time.monotonic() + 1.0
        while not child_ledger_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        early = child_ledger_file.exists()
        stand_in.communicate("| STATUS | held back\n", timeout=20)
    assert not early, "the file appeared before the row was sent"
    assert child_ledger_file.read_text() == "| STATUS | held back\n"


def test_an_empty_child_ledger_file_is_not_read_as_the_row(tmp_path: Path) -> None:
    rows = tmp_path / "rows.md"
    rows.write_text("")
    later = threading.Timer(0.5, rows.write_text, args=("| STATUS | late\n",))
    later.start()
    try:
        assert wait_for_child_rows(rows) == "| STATUS | late\n"
    finally:
        later.join()


def test_the_tick_does_not_wait_for_the_check(tmp_path: Path) -> None:
    options, calls = _options(tmp_path, 1, dispatch=True)
    spawned = tmp_path / "spawned.txt"
    options = options.model_copy(
        update={
            "lane_brief_root": _stand_in_plugin(tmp_path / "p5", spawned, sleep=3.0)
        }
    )
    started = time.monotonic()
    _tick(options)
    assert time.monotonic() - started < 2.5, "the tick waited on the check"
    assert len(_wait_for(calls, 1)) == 1


def test_a_check_slower_than_the_assembly_bound_still_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned = tmp_path / "spawned.txt"
    plugin = _stand_in_plugin(tmp_path / "plugin", spawned, sleep=3.0)
    monkeypatch.setattr(job_exit_brief, "ASSEMBLE_TIMEOUT_S", 1)
    refusal = job_exit_brief.prepare_job_brief(
        "body",
        lane="job-exit-fix-x",
        ticket="OMN-19998",
        model="sonnet",
        brief_path=tmp_path / "brief.md",
        root=plugin,
        ledger_rows=lambda _hours: "",
        ledger_range=lambda *_range: "",
    )
    assert refusal is None, refusal


def test_the_check_bound_covers_its_900_second_queue_wait() -> None:
    assert job_exit_brief.CHECK_TIMEOUT_S > 900
