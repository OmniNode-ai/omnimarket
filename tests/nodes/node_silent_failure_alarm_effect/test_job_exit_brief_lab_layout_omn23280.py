# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm's brief passes the real lane-brief check under the lab check unit's ledger layout (OMN-23280).

The recorded case: 16 job-exit episodes were refused at ``lane_brief.py check`` on a lab host with the 3a.3
refusals ``differs from a fresh landing RULING lookup`` and ``authority citation is outside the ledger and
archive``. The brief pasted citations naming the snapshot file the alarm wrote, and the lab check unit rebuilds
the shipped ledger as the governed ledger name, so every citation was outside the ledger. Here the real
``lane_brief.py`` builds the brief, the snapshot bytes are copied into a directory under that name, and the
real check runs over them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.handlers.ledger_row_grammar import GOVERNED_LEDGER_NAMES
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.job_exit_brief import (
    LANDING_RULING_LANE,
    LANDING_RULING_TS,
    prepare_job_brief,
)
from tests.nodes.node_silent_failure_alarm_effect.test_job_exit_brief_checked_omn18603 import (
    _plugin,
)

# The suite's autouse fixture repoints OMNI_HOME per test; the rules script resolves the ledger tooling from the
# real one, so it is read at import. The real check runs where the omni plugin is installed; a runner without it
# still runs the layout test beside it, which uses a stand-in plugin.
REAL_OMNI_HOME = os.environ.get("OMNI_HOME", "")
pytestmark = pytest.mark.unit

LANE_BRIEF = "skills/lane-brief/scripts/lane_brief.py"
LANDING_ROW = (
    f"{LANDING_RULING_TS} | RULING | lane={LANDING_RULING_LANE} | ticket=OMN-17427 | kind=decision "
    '| "take the model out of the loop" | PR landing runs with no model in the loop'
)
WINDOW_ROW = "2026-12-17T09:00:00Z | MSG | from=seed | to=all | marker=window-row"


def test_the_brief_passes_the_check_under_the_lab_unit_ledger_name(
    tmp_path: Path,
) -> None:
    plugin = os.environ.get("OMNI_PLUGIN_ROOT")
    script = Path(plugin) / LANE_BRIEF if plugin else None
    if script is None or not script.is_file():
        return  # no installed plugin on this runner: the layout test below holds the name
    brief = tmp_path / "briefs" / "job-exit-x.md"
    refusal = prepare_job_brief(
        "## 1. Brief\n\nbody\n",
        lane="job-exit-fix-x",
        ticket="OMN-19998",
        model="sonnet",
        brief_path=brief,
        root=None,
        env={"LANE_BRIEF_CHECK_WHERE": "local", "OMNI_HOME": REAL_OMNI_HOME},
        ledger_rows=lambda _hours: WINDOW_ROW,
        ledger_range=lambda *_range: LANDING_ROW,
    )
    assert brief.is_file(), refusal
    # The snapshot is the one file beside the brief that is not the brief, wherever the handler puts it.
    [snapshot] = (
        f for f in (tmp_path / "briefs").rglob("*") if f.is_file() and f != brief
    )
    lab = tmp_path / "lab-unit"
    lab.mkdir()
    ledger = lab / min(GOVERNED_LEDGER_NAMES)
    shutil.copyfile(snapshot, ledger)
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            str(script),
            "--ledger",
            str(ledger),
            "check",
            str(brief),
            "--recompute",
            "--where",
            "local",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "OMNI_HOME": REAL_OMNI_HOME},
    )
    out = done.stdout + done.stderr
    assert "outside the ledger and archive" not in out, out
    assert "differs from a fresh landing RULING lookup" not in out, out
    assert done.returncode == 0, out


def test_the_snapshot_is_written_under_the_lab_unit_ledger_name(
    tmp_path: Path,
) -> None:
    """The layout the real check above relies on, held on a runner with no installed plugin."""
    brief = tmp_path / "briefs" / "job-exit-x.md"
    prepare_job_brief(
        "## 1. Brief\n\nbody\n",
        lane="job-exit-fix-x",
        ticket="OMN-19998",
        model="sonnet",
        brief_path=brief,
        root=_plugin(tmp_path / "plugin"),
        env={},
        ledger_rows=lambda _hours: WINDOW_ROW,
        ledger_range=lambda *_range: LANDING_ROW,
    )
    snapshot = brief.with_name(brief.name + ".ledger") / min(GOVERNED_LEDGER_NAMES)
    assert WINDOW_ROW in snapshot.read_text(encoding="utf-8")
