# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""start_look counted_starts: twenty jobs, once without and once with the look, each pass its own process.

The expected table comes from the ticket's words: every job is started once, in the order given, and the
look's answer says what is wrong with the labels the job claims. A start with no stored row is unknown.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from .counted_starts import PLACER_EXITS
from .counted_starts_compare import differences

pytestmark = pytest.mark.unit

REPO = Path(__file__).parents[3]
#: The time limit of one child pass, its imports included.
PASS_MUST_END_SECONDS = 120
LANES = [f"q-{number:02d}" for number in range(1, 21)]
EXPECTED_ANSWERS = {
    **dict.fromkeys(("q-01", "q-02", "q-03", "q-04"), "clean"),
    **dict.fromkeys(("q-06", "q-08", "q-10", "q-12"), "clean"),
    **dict.fromkeys(("q-05", "q-09", "q-14", "q-07", "q-16"), "named"),
    **dict.fromkeys(("q-11", "q-18"), "pending"),
    **dict.fromkeys(("q-13", "q-15", "q-17", "q-19", "q-20"), "not_judged"),
}


def _child(
    argv: list[str], home: Path, stdin: str = ""
) -> subprocess.CompletedProcess[str]:
    """A process of its own whose home and state folders are the same for every pass."""
    folders = {
        "HOME": str(home / "home"),
        "ONEX_STATE_DIR": str(home / "state"),
        "OMNI_HOME": str(home / "omni"),
    }
    return subprocess.run(
        [sys.executable, "-m", *argv],
        cwd=REPO,
        env={**os.environ, **folders},
        input=stdin,
        capture_output=True,
        text=True,
        timeout=PASS_MUST_END_SECONDS,
        check=False,
    )


def one_pass(mode: str, root: Path) -> dict[str, Any]:
    """Run one pass and read back its starts, its rows and the count of the look's own counting program."""
    done = _child(
        ["tests.nodes.node_lab_fill_temporal_effect.counted_starts", mode, str(root)],
        root.parent,
    )
    assert done.returncode == 0, done.stderr
    seen: dict[str, Any] = json.loads(done.stdout.splitlines()[-1])
    log = root / "starts.jsonl"
    seen["starts"] = [json.loads(line) for line in log.read_text().splitlines()]
    rows_file = root / ".onex_state" / "lane-queue" / "start-look.jsonl"
    rows = rows_file.read_text().splitlines() if rows_file.is_file() else []
    seen["rows"] = [json.loads(row) for row in rows]
    seen["stderr"] = done.stderr
    counted = _child(
        [
            "omnimarket.nodes.node_lab_fill_temporal_effect.runtime_start_look_count",
            str(rows_file),
        ],
        root.parent,
        json.dumps(
            {"starts": [{"run_id": "run-1", "lane": s["lane"]} for s in seen["starts"]]}
        ),
    )
    assert counted.returncode == 0, counted.stderr
    seen["count"] = json.loads(counted.stdout)
    return seen


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One root for every pass, so the argument and environment bytes can be equal."""
    return tmp_path_factory.mktemp("counted") / "root"


@pytest.fixture(scope="module")
def without(root: Path) -> dict[str, Any]:
    return one_pass("without", root)


def _unknown(seen: dict[str, Any]) -> list[str]:
    return [start["lane"] for start in seen["count"]["unknown"]]


def _unstored(seen: dict[str, Any]) -> list[str]:
    stored = {row["lane"] for row in seen["rows"]}
    return [start["lane"] for start in seen["starts"] if start["lane"] not in stored]


def test_start_look_counted_starts_without_the_look(without: dict[str, Any]) -> None:
    assert [start["lane"] for start in without["starts"]] == LANES
    assert without["rows"] == []
    assert _unknown(without) == LANES
    assert set(PLACER_EXITS) <= set(LANES)


def test_start_look_counted_starts_are_the_same_with_the_look(
    root: Path, without: dict[str, Any]
) -> None:
    seen = one_pass("with", root)
    assert differences(without, seen) == []
    assert {row["lane"]: row["answer"] for row in seen["rows"]} == EXPECTED_ANSWERS
    assert len(seen["rows"]) == 20
    assert _unknown(seen) == []
    assert seen["count"]["clean"] == 8
    assert seen["count"]["named"] == 5
    assert seen["count"]["pending"] == 2
    assert seen["count"]["not_judged"] == 5


#: Fault of the look, and the number of starts left with no stored row; None where it depends on row sizes.
BROKEN = {
    "off": 20,
    "raises": 20,
    "hangs": 20,
    "slow": None,
    "file-full": 20,
    "file-partial": None,
    "missing-module": 20,
    "unwritable": 20,
    "twice": 0,
    "exit-at-once": None,
}


@pytest.mark.parametrize("fault", sorted(BROKEN))
def test_start_look_counted_starts_when_the_look_breaks(
    root: Path, without: dict[str, Any], fault: str
) -> None:
    seen = one_pass(fault, root)
    assert differences(without, seen) == []
    assert _unknown(seen) == _unstored(seen)
    if (unstored := BROKEN[fault]) is not None:
        assert len(_unknown(seen)) == unstored
    if fault == "off":
        assert seen["stderr"].count("START-LOOK off") == 1
    if fault == "slow":
        assert {f["reason"] for r in seen["rows"] for f in r["findings"]} == {
            "over the time limit"
        }
        assert seen["count"]["not_judged"] == len(seen["rows"])
    if fault == "file-partial":
        assert 0 < len(seen["rows"]) < 20
    if fault == "twice":
        assert len(seen["rows"]) == 20


#: A wrong version of the look, and what the comparison must name.
PLANTED = {
    "planted-drop": ["start count: 20 != 19", "missing start: q-07"],
    "planted-late": ["order: position 7 is q-07 without and q-08 with"],
    "planted-past-deadline": ["missing start: q-08", "missing start: q-20"],
    "planted-text": ["q-07: text differs"],
}


@pytest.mark.parametrize("plant", sorted(PLANTED))
def test_start_look_counted_starts_name_a_planted_wrong_version(
    root: Path, without: dict[str, Any], plant: str
) -> None:
    named = differences(without, one_pass(plant, root))
    assert set(PLANTED[plant]) <= set(named), named
