# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19454: the ticket's run checks accept only the runs that prove its criteria.

The contract proves the nightly install canary with three ``gh`` commands. A
command that accepts any run proves nothing, so each one is run here as written
in the contract, against four runs recorded from GitHub: the planted run, the
manual run, a nightly, and run 48480390982 that failed at the old install line.
Only ``gh`` is replaced, by a stand-in that applies the command's own filter to
the recorded answer.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[2]
_CONTRACT = _REPO / "contracts" / "OMN-19454.yaml"
_RUNS: dict[str, Any] = json.loads(
    (_REPO / "tests" / "ci" / "fixtures" / "omn19454_canary_runs.json").read_text(
        encoding="utf-8"
    )
)
# Answers with the recorded JSON put through the --jq filter the command names,
# and refuses a command that leaves out what makes it read the right runs.
_GH = """#!/bin/sh
case "$*" in *"$GH_MUST_SAY"*) ;; *) echo "gh stand-in: missing $GH_MUST_SAY" >&2; exit 9 ;; esac
while [ $# -gt 0 ]; do [ "$1" = --jq ] && filter=$2; shift; done
exec jq -r "$filter" "$GH_ANSWER"
"""


def _accepts(item_id: str, answer: Any, tmp_path: Path, must_say: str) -> bool:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    item = next(i for i in contract["dod_evidence"] if i["id"] == item_id)
    (check,) = [c for c in item["checks"] if c["check_type"] == "command"]
    gh = tmp_path / "gh"
    gh.write_text(_GH, encoding="utf-8")
    gh.chmod(0o755)
    recorded = tmp_path / "answer.json"
    recorded.write_text(json.dumps(answer), encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "GH_ANSWER": str(recorded),
        "GH_MUST_SAY": must_say,
    }
    done = subprocess.run(
        ["bash", "-o", "pipefail", "-c", check["check_value"]],
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert "stand-in" not in done.stderr, done.stderr
    assert "jq: error" not in done.stderr, done.stderr
    return done.returncode == 0


def _one_leg(run: str, conclusion: str) -> dict[str, Any]:
    """The recorded run with only its Linux leg changed to this conclusion."""
    changed: dict[str, Any] = copy.deepcopy(_RUNS[run])
    leg = next(j for j in changed["jobs"] if j["name"] == "canary (ubuntu-latest)")
    leg["conclusion"] = leg["steps"][0]["conclusion"] = conclusion
    return changed


def _planted(answer: Any, tmp_path: Path) -> bool:
    run = f"run view {_RUNS['planted']['databaseId']} "
    return _accepts("dod-ac2-planted-pin-run", answer, tmp_path, run)


def _manual(answer: Any, tmp_path: Path) -> bool:
    run = f"run view {_RUNS['manual']['databaseId']} "
    return _accepts("dod-ac3-manual-run", answer, tmp_path, run)


def _nightly(answer: Any, tmp_path: Path) -> bool:
    newest = "--event schedule --branch dev --status completed --limit 1 "
    return _accepts("dod-ac1-newest-nightly", answer, tmp_path, newest)


def _ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_each_check_accepts_the_run_that_proves_it(tmp_path: Path) -> None:
    assert _planted(_RUNS["planted"], tmp_path)
    assert _manual(_RUNS["manual"], tmp_path)
    assert _nightly([{"conclusion": "success", "createdAt": _ago(25)}], tmp_path)


@pytest.mark.parametrize("run", ["manual", "nightly", "old_line"])
def test_the_planted_pin_check_refuses_another_run(run: str, tmp_path: Path) -> None:
    assert not _planted(_RUNS[run], tmp_path)


@pytest.mark.parametrize("run", ["planted", "nightly", "old_line"])
def test_the_manual_run_check_refuses_another_run(run: str, tmp_path: Path) -> None:
    assert not _manual(_RUNS[run], tmp_path)


def test_one_platform_alone_proves_neither_criterion(tmp_path: Path) -> None:
    assert not _planted(_one_leg("planted", "success"), tmp_path)
    assert not _manual(_one_leg("manual", "failure"), tmp_path)


@pytest.mark.parametrize(
    "runs",
    [
        pytest.param([], id="no nightly"),
        pytest.param([("failure", 2)], id="failed"),
        pytest.param([("success", 27)], id="stopped"),
    ],
)
def test_the_nightly_check_refuses(
    runs: list[tuple[str, float]], tmp_path: Path
) -> None:
    answer = [{"conclusion": c, "createdAt": _ago(h)} for c, h in runs]
    assert not _nightly(answer, tmp_path)
