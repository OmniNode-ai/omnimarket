# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25070 AC35: the recorded runs on an Apple Silicon Mac and on Linux x86_64.

Each record is the result file of tests/e2e/test_onex_install_recording_omn25070.py,
run three times on each platform in an empty HOME. This test reads the records and
checks that every run went through install, onex, onex update, the onex TUI's
/update, onex uninstall --dry-run, onex uninstall and install again, each step
exiting 0, with the time of each step recorded.

Failure modes each check catches: a platform with fewer than three runs (the merge
base has none); a run that skipped a step, including /update; a step that failed
or timed out; a --dry-run that removed onex; a step with no recorded time; a Mac
fresh install that took 90 seconds or more; a /update that wrote something other
than one of its own answers (an error, or "not installed by the onex installer").
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

RECORDS = (
    Path(__file__).resolve().parents[2]
    / "contracts"
    / "evidence"
    / "OMN-25070"
    / "ac35"
)
PLATFORMS = (("Darwin", "arm64"), ("Linux", "x86_64"))
STEPS = (
    "install",
    "onex_version",
    "store_test_sign_in",
    "onex",
    "onex_update",
    "onex_tui_update",
    "onex_uninstall_dry_run",
    "onex_uninstall",
    "install_again",
)
RUNS_PER_PLATFORM = 3
MAC_INSTALL_LIMIT_SECONDS = 90.0
# /update's own answers for an onex the installer put in place (tui_design.yaml:
# update_current, update_ahead, update_installed); an error or "not installed by
# the onex installer" is not one of them.
UPDATE_ANSWER = re.compile(
    r"^(Version \S+ already installed"
    r"|onex \S+ is newer than \S+; nothing was changed\."
    r"|Installed version: onex \S+\.)$"
)
# What its window says since OMN-26620 AC232, in a record made after that.
WINDOW_ANSWER = re.compile(
    r"onex \S+ is the newest version\."
    r"|onex \S+ is newer than \S+, the newest one in the package index\."
    r"|onex \S+ +→ +\d\S*"
)


def _records() -> list[dict[str, Any]]:
    assert RECORDS.is_dir(), f"no AC35 records at {RECORDS}"
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(RECORDS.glob("*.json"))
    ]


@pytest.mark.parametrize(("system", "machine"), PLATFORMS)
def test_three_recorded_runs_on_each_platform(system: str, machine: str) -> None:
    runs = [
        r
        for r in _records()
        if (r["platform_system"], r["platform_machine"]) == (system, machine)
    ]
    assert len(runs) >= RUNS_PER_PLATFORM, (system, machine, len(runs))


def test_every_run_goes_through_every_step_and_each_exits_zero() -> None:
    records = _records()
    assert records, "no AC35 records"
    for record in records:
        steps = record["steps"]
        assert [s["name"] for s in steps] == list(STEPS), [s["name"] for s in steps]
        for step in steps:
            assert step["returncode"] == 0, (step["name"], step["stderr"][-400:])
            assert not step["timed_out"], step["name"]
            assert step["seconds"] > 0, step["name"]
        assert record["dry_run_left_onex_in_place"], (
            "onex uninstall --dry-run removed onex"
        )
        total = sum(float(s["seconds"]) for s in steps)
        assert abs(record["total_seconds"] - total) < 0.01, (
            record["total_seconds"],
            total,
        )


def test_each_mac_fresh_install_takes_under_90_seconds() -> None:
    mac = [r for r in _records() if r["platform_system"] == "Darwin"]
    assert mac, "no Mac records"
    for record in mac:
        install = next(s for s in record["steps"] if s["name"] == "install")
        assert install["seconds"] < MAC_INSTALL_LIMIT_SECONDS, install["seconds"]


def test_the_tui_update_step_answered() -> None:
    for record in _records():
        step = next(s for s in record["steps"] if s["name"] == "onex_tui_update")
        answer = json.loads(step["stdout"].strip().splitlines()[-1])
        if "said" in answer:
            assert WINDOW_ANSWER.search(answer["said"]), answer
            continue
        assert answer["wrote"][0].endswith("/update"), answer
        assert any(UPDATE_ANSWER.match(line) for line in answer["wrote"][1:]), answer
