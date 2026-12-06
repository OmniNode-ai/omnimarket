# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The job-exit brief is built through the lane-brief assembly and checked before any lane is sent (OMN-18603).

Recorded case: the alarm held 88 open failing-job episodes and dispatched none. Its brief was a plain-text
``Job-exit alarm / Episode / Label`` file that onex-remote-lane refuses with REMOTE-LANE-BRIEF-UNCHECKED, and every
FRICTION row ended ``no lane sent for episode ...: dispatch unconfigured``. The brief writers in the sibling repository
build their brief through ``prepare_brief`` (rules block, ticket text, section 3a) and run ``lane_brief.py check`` on the
file; the alarm now takes the same assembly as an injected ``brief_preparer`` (``prepare_brief``'s own signature).
The stand-in assembler below writes what the real one writes (the rules-block heading and section 3a) and the stand-in
check reads exactly those two markers, the first two reasons ``lane_brief.py check`` printed for the plain brief.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_silent_failure_alarm_effect.handlers import (
    handler_silent_failure_alarm as module,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
)
from tests.helpers.fake_alarm_ledger import FileBackedAlarmLedger
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    world,
)

pytestmark = pytest.mark.unit

RULES = "# Standing rules for every dispatched lane"
SECTION = "## 3a. Constraints"
REFUSAL = "REFUSED: the standing rules block was not pasted"


def check(path: Path) -> list[str]:
    """The stand-in for ``lane_brief.py check <brief>``: the reasons it refuses, empty when it passes."""
    text = path.read_text(encoding="utf-8")
    return [
        r for r, ok in ((RULES, RULES in text), (SECTION, SECTION in text)) if not ok
    ]


class Assembler:
    """The stand-in for ``prepare_brief(send, parent, brief_path)``: None when the brief passed, else the reasons."""

    def __init__(self, refuse: str | None = None) -> None:
        self.refuse = refuse
        self.sends: list[object] = []

    def __call__(self, send, parent, brief_path: Path) -> str | None:
        self.sends.append(send)
        if self.refuse:
            return self.refuse
        brief_path.write_text(
            f"{send['brief']}\n{RULES}\n{SECTION}\n", encoding="utf-8"
        )
        return None


def _launchctl(tmp_path: Path, labels: list[str]) -> Path:
    script = tmp_path / "launchctl"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if sys.argv[1] == 'list':\n"
        + "".join(f"    print('-\\t1\\t{label}')\n" for label in labels)
        + "else:\n"
        "    print('\\truns = 11')\n"
        "    print('\\tlast exit code = 1')\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


class Runner:
    def __init__(
        self, tmp_path: Path, monkeypatch, labels, dispatch, assembler
    ) -> None:
        self.popen: list[list[str]] = []
        real = module.subprocess.Popen

        def popen(cmd, **kwargs):
            # Only the detached dispatch is recorded; the launchctl reads run for real.
            if kwargs.get("start_new_session"):
                self.popen.append(list(cmd))
                return None
            return real(cmd, **kwargs)

        monkeypatch.setattr(module.subprocess, "Popen", popen)
        self.options: ModelSilentFailureAlarmOptions = world(tmp_path).model_copy(
            update={
                "launchctl": str(_launchctl(tmp_path, labels)),
                "dispatch_command": dispatch,
                "brief_dir": tmp_path / "briefs",
            }
        )
        self.ledger = FileBackedAlarmLedger(tmp_path / "rows.md")
        self.ledger.path.write_text("", encoding="utf-8")
        self.assembler = assembler

    def tick(self, now: datetime = HOST_NOW) -> tuple[str, ...]:
        handler = HandlerSilentFailureAlarm(
            self.options, ledger=self.ledger, brief_preparer=self.assembler
        )
        result = handler.handle(ModelSilentFailureAlarmRequest(now=now, apply=True))
        return tuple(result.rows)


DISPATCH = ("/bin/true",)


def test_a_written_job_exit_brief_passes_the_lane_brief_check(
    tmp_path, monkeypatch
) -> None:
    assembler = Assembler()
    run = Runner(
        tmp_path, monkeypatch, ["ai.omninode.work-ledger-copy"], DISPATCH, assembler
    )
    rows = run.tick()
    [cmd] = run.popen
    brief = Path(cmd[cmd.index("--brief") + 1])
    assert check(brief) == [], (
        "the brief handed to the runner fails lane_brief.py check"
    )
    text = brief.read_text(encoding="utf-8")
    assert "Job-exit alarm" in text
    assert "Label: ai.omninode.work-ledger-copy" in text
    [send] = assembler.sends
    assert send["kind"] == "job-exit"
    assert send["ticket"] == "OMN-19998"
    assert send["model"] == "sonnet"
    assert any("lane job-exit-fix dispatched for episode" in r for r in rows)


def test_a_refused_brief_lands_its_typed_refusal_in_the_friction_row(
    tmp_path, monkeypatch
) -> None:
    run = Runner(
        tmp_path,
        monkeypatch,
        ["ai.omninode.work-ledger-copy"],
        DISPATCH,
        Assembler(REFUSAL),
    )
    rows = [r for r in run.tick() if "class=job-exit" in r]
    [row] = rows
    assert run.popen == [], "the runner was called for a brief the check refused"
    assert REFUSAL in row
    assert "no lane sent for episode" in row
    assert "dispatch unconfigured" not in row
    assert "dispatched for episode" not in row
    status = [r for r in run.ledger.appended if "dispatched=no" in r]
    assert status
    assert REFUSAL in status[0]


def test_the_cap_holds_with_88_open_streaks(tmp_path, monkeypatch) -> None:
    labels = [f"ai.omninode.job-{n:02d}" for n in range(88)]
    run = Runner(tmp_path, monkeypatch, labels, DISPATCH, Assembler())
    streaks = [
        {
            "label": label,
            "runs": 11,
            "streak": 5,
            "last_exit": 1,
            "episode": f"ep-20261101T0000Z-{label.removeprefix('ai.omninode.')}",
            "opened_at": "2026-11-01T00:00:00Z",
            "cause": "failed-exit",
            "last_run_at": "2026-11-01T15:00:00Z",
        }
        for label in labels
    ]
    run.options.job_state_file.write_text(
        json.dumps({"streaks": streaks}), encoding="utf-8"
    )
    run.tick()
    assert len(run.popen) == 3, "one run sends at most 3 new lanes"
    first = {c[c.index("--lane") + 1] for c in run.popen}
    run.tick(HOST_NOW + timedelta(minutes=5))
    assert len(run.popen) == 6
    lanes = [c[c.index("--lane") + 1] for c in run.popen]
    assert len(set(lanes)) == 6, "a job label with an open lane is never sent a second"
    assert first <= set(lanes)
    state = json.loads(run.options.job_state_file.read_text(encoding="utf-8"))
    assert sum(1 for s in state["streaks"] if s["dispatched"]) == 6


def test_an_unset_dispatch_writes_one_alarm_row_per_day_not_one_per_job(
    tmp_path, monkeypatch
) -> None:
    labels = [f"ai.omninode.job-{n:02d}" for n in range(12)]
    run = Runner(tmp_path, monkeypatch, labels, None, Assembler())
    day = datetime(2026, 11, 1, 15, 33, tzinfo=UTC)
    for minutes in (0, 5, 300):
        run.tick(day + timedelta(minutes=minutes))
    unset = [r for r in run.ledger.appended if "class=dispatch-unset" in r]
    assert len(unset) == 1
    assert "FRICTION" in unset[0]
    assert "lane=silent-failure-alarm" in unset[0]
    assert not [r for r in run.ledger.appended if "dispatched=no" in r], (
        "one STATUS row per job again"
    )
    run.tick(day + timedelta(days=1))
    assert len([r for r in run.ledger.appended if "class=dispatch-unset" in r]) == 2
