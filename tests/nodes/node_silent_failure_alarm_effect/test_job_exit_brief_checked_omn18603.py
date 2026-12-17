# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The job-exit alarm writes a brief the lane-brief check passes, and says what it did (OMN-18603).

The recorded case: 88 failing-job episodes open and no lane dispatched, every FRICTION row ending
``dispatch unconfigured``. The alarm wrote a plain-text brief that onex-remote-lane refuses with
REMOTE-LANE-BRIEF-UNCHECKED, and the dispatch command was dropped. Here the handler runs against a stand-in
``launchctl`` and a stand-in lane-brief skill whose ``check`` refuses a brief that lacks the rules block or the
section 3a, the same two things the real check refuses a bare brief for (the plugin repo's
test_brief_writers_checked.py). The real ``lane_brief.py check`` over a written brief is the lab proof in the PR.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
)
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    world,
)

pytestmark = pytest.mark.unit

RULES_HEAD = "# Standing rules for every dispatched lane"

LANE_BRIEF = """import sys
cmd = next(a for a in sys.argv[1:] if a in ("constraints", "ticket-text", "check"))
if cmd == "constraints":
    print("## 3a. Constraints\\n\\nROUTE: band=B3 score=10 dims=S2A1R1V2N1C1J1 dest=lab model=sonnet effort=high")
elif cmd == "ticket-text":
    print("ticket-text: OMN-19998 read=2026-12-06T00:00:00Z")
else:
    text = open(sys.argv[sys.argv.index("check") + 1], encoding="utf-8").read()
    missing = []
    if "%(head)s" not in text:
        missing.append("the standing rules block was not pasted")
    if "## 3a. Constraints" not in text:
        missing.append("no '## 3a. Constraints' section")
    for reason in missing:
        print("REFUSED " + reason)
    sys.exit(3 if missing else 0)
"""


def _plugin(root: Path, rules: str = RULES_HEAD) -> Path:
    """A stand-in omni plugin root: the rules block script and the lane-brief script."""
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "lane_rules_block.py").write_text(f"print({rules!r})\n")
    script = root / "skills" / "lane-brief" / "scripts"
    script.mkdir(parents=True)
    (script / "lane_brief.py").write_text(LANE_BRIEF % {"head": RULES_HEAD})
    return root


def _launchctl(tmp_path: Path, jobs: int) -> Path:
    script = tmp_path / "launchctl"
    lines = "".join(
        f"    print('-\\t1\\tai.omninode.job-{n:03d}')\n" for n in range(jobs)
    )
    script.write_text(
        f"#!{sys.executable}\nimport sys\nif sys.argv[1] == 'list':\n{lines}"
        "else:\n    print('\\truns = 11')\n    print('\\tlast exit code = 1')\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _dispatcher(tmp_path: Path) -> tuple[Path, Path]:
    calls = tmp_path / "dispatch-calls.txt"
    script = tmp_path / "dispatch.py"
    script.write_text(
        f"import sys\nopen({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
    )
    return script, calls


def _options(
    tmp_path: Path, jobs: int, *, dispatch: bool, rules: str = RULES_HEAD
) -> tuple[ModelSilentFailureAlarmOptions, Path]:
    script, calls = _dispatcher(tmp_path)
    options: ModelSilentFailureAlarmOptions = world(tmp_path).model_copy(
        update={
            "launchctl": str(_launchctl(tmp_path, jobs)),
            "dispatch_command": (sys.executable, str(script)) if dispatch else None,
            "brief_dir": tmp_path / "briefs",
            "job_state_file": tmp_path / "job-state.json",
            "job_max_opened": 100,
            # A job with no map entry names no ticket and sends no lane (OMN-27751), so each stand-in job is mapped.
            "job_tickets": {
                f"ai.omninode.job-{n:03d}": "OMN-26609" for n in range(jobs)
            },
            "lane_brief_root": _plugin(tmp_path / "plugin", rules),
            "dispatch_unconfigured_state_file": tmp_path / "unconfigured.json",
        }
    )
    return options, calls


def _tick(options: ModelSilentFailureAlarmOptions, hours: int = 0) -> tuple[str, ...]:
    result = HandlerSilentFailureAlarm(options).handle(
        ModelSilentFailureAlarmRequest(
            now=HOST_NOW + timedelta(hours=hours), apply=True
        )
    )
    return result.rows


def _dispatched(calls: Path) -> list[str]:
    return calls.read_text().splitlines() if calls.exists() else []


def _wait_for(calls: Path, count: int) -> list[str]:
    import time

    deadline = time.monotonic() + 20
    while len(_dispatched(calls)) < count and time.monotonic() < deadline:
        time.sleep(0.05)
    return _dispatched(calls)


def test_a_written_job_exit_brief_passes_the_lane_brief_check(tmp_path: Path) -> None:
    options, calls = _options(tmp_path, 1, dispatch=True)
    rows = _tick(options)
    [call] = _wait_for(calls, 1)
    brief = Path(call.split("--brief ")[1].split()[0])
    check = subprocess.run(
        [
            sys.executable,
            str(options.lane_brief_root / "skills/lane-brief/scripts/lane_brief.py"),
            "check",
            str(brief),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, check.stdout + check.stderr
    text = brief.read_text()
    assert "Episode: ep-" in text
    assert "Label: ai.omninode.job-000" in text
    friction = next(r for r in rows if "class=job-exit" in r)
    assert "lane job-exit-fix dispatched for episode" in friction


def test_a_brief_the_check_refuses_puts_the_typed_refusal_in_the_childs_status_row(
    tmp_path: Path, child_ledger_file: Path
) -> None:
    import time

    options, calls = _options(tmp_path, 1, dispatch=True, rules="no rules heading here")
    _tick(options)
    deadline = time.monotonic() + 20
    while not child_ledger_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    status = child_ledger_file.read_text()
    assert "| STATUS |" in status
    assert "dispatched=no" in status
    assert "REMOTE-LANE-BRIEF-UNCHECKED" in status
    assert "the standing rules block was not pasted" in status
    assert "dispatch unconfigured" not in status
    assert _dispatched(calls) == [], (
        "the runner was called for a brief the check refused"
    )


def test_dispatch_is_capped_at_three_lanes_a_run_with_88_open_streaks(
    tmp_path: Path,
) -> None:
    options, calls = _options(tmp_path, 88, dispatch=True)
    rows = _tick(options)
    assert len(_wait_for(calls, 3)) == 3
    assert len([r for r in rows if "dispatched for episode" in r]) == 3
    capped = [r for r in rows if "class=job-exit" in r and "dispatch cap" in r]
    assert len(capped) == 85, len(capped)
    # the next run sends the next three: the open episodes are retried, never dispatched past the cap
    _tick(options, hours=1)
    assert len(_wait_for(calls, 6)) == 6
    labels = [c.split("--lane ")[1].split()[0] for c in _dispatched(calls)]
    assert len(set(labels)) == 6, "one open lane per job label"


def test_an_unset_dispatch_command_writes_one_alarm_row_a_day_not_one_per_job(
    tmp_path: Path,
) -> None:
    options, calls = _options(tmp_path, 88, dispatch=False)
    first = _tick(options)
    assert [r for r in first if "class=job-exit" in r] == []
    own = [r for r in first if "class=dispatch-unconfigured" in r]
    assert len(own) == 1, own
    assert "open_episodes=88" in own[0]
    assert "dispatch_command" in own[0]
    assert _dispatched(calls) == []
    same_day = _tick(options, hours=2)
    assert [r for r in same_day if "class=dispatch-unconfigured" in r] == []
    next_day = _tick(options, hours=26)
    assert len([r for r in next_day if "class=dispatch-unconfigured" in r]) == 1
