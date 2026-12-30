# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC18 of OMN-28116: a fill pass tells the parent lane, once per line and reason, which lines it left waiting or closed.

Every test runs ``main``, the CronJob's own entry, with the ledger append command replaced by a script that records the
rows it is given, so the rows asserted on are the rows the pass sends.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LOADED_AT_PREFIX,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _Lab,
    _one_at_a_time,
    _settings,
)

pytestmark = pytest.mark.unit

PARENT = "orchestrator-test-parent"

_APPEND = """\
import json, sys
log, fail = sys.argv[1], sys.argv[2]
if __import__("os").path.exists(fail):
    sys.stderr.write("broker down")
    sys.exit(1)
rows = sys.stdin.read()
request = sys.argv[sys.argv.index("--request-id") + 1]
with open(log, "a") as out:
    out.write(json.dumps({"request_id": request, "rows": rows}) + "\\n")
print(json.dumps({"status": "accepted"}))
"""


class _Ledger:
    def __init__(self, tmp_path: Path) -> None:
        self.script = tmp_path / "append.py"
        self.script.write_text(_APPEND, encoding="utf-8")
        self.log = tmp_path / "appended.jsonl"
        self.fail = tmp_path / "fail"

    def env(self) -> dict[str, str]:
        return {
            "ONEX_LEDGER_BUS_APPEND_COMMAND": f"{sys.executable} {self.script} {self.log} {self.fail}",
            "ONEX_HOST_NAME": "test-host",
        }

    def appended(self) -> list[str]:
        if not self.log.exists():
            return []
        lines = self.log.read_text().splitlines()
        return [row for line in lines for row in json.loads(line)["rows"].split("\n")]

    def messages(self) -> list[str]:
        return [row for row in self.appended() if " | MSG | " in row]


def _lab(tmp_path: Path, running: int = 0) -> _Lab:
    settings = _settings().model_copy(update={"place_flags": ("--parent", PARENT)})
    return _Lab(tmp_path, settings=settings, running=running)


def _run(lab: _Lab, ledger: _Ledger, after_s: int = 0) -> int:
    return main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
        ],
        store=lab.store,
        environ=ledger.env(),
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0 + timedelta(seconds=after_s),
    )


def _answering(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch, *answers: tuple[int, str]
) -> None:
    """A runner that gives the next of ``answers`` to each start of a line; the last one is repeated."""
    given: dict[str, int] = {}

    def make(
        settings: lane_queue.ModelLaneQueueSettings, /
    ) -> Callable[[lane_queue.ModelLaneQueueLine], tuple[int, str]]:
        def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            at = given.get(line.lane, 0)
            given[line.lane] = at + 1
            code, words = answers[min(at, len(answers) - 1)]
            return code, words.format(lane=line.lane)

        return place

    monkeypatch.setattr(lab, "_make_placer", make)


class _Killed(BaseException):
    """The pod's deadline: nothing after this point of the pass runs."""


def _p0(lab: _Lab, lane: str, waited_s: int) -> None:
    """Mark a queued line P0 and date its load ``waited_s`` before the pass."""
    document = lab.queue.document(lane) or ""
    lab.queue.put_document(
        lane, document.replace("proves: AC1", "proves: AC1\\npriority: P0")
    )
    loaded = T0 - timedelta(seconds=waited_s)
    lab.queue.put_document(
        LOADED_AT_PREFIX + lane, loaded.strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def _no_host(lab: _Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    def make(
        settings: lane_queue.ModelLaneQueueSettings, /
    ) -> Callable[[lane_queue.ModelLaneQueueLine], tuple[int, str]]:
        def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            return 75, f"status=no-host exit=75 lane={line.lane}"

        return place

    monkeypatch.setattr(lab, "_make_placer", make)


def test_a_p0_line_waiting_longer_than_one_pass_is_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab, ledger = _lab(tmp_path), _Ledger(tmp_path)
    _p0(lab, "q-1", waited_s=4500)
    _no_host(lab, monkeypatch)
    assert _run(lab, ledger) == 0
    (message,) = ledger.messages()
    assert f" | to={PARENT} | " in message
    assert "q-1 age=4500s reason=" in message
    assert "first_placement_after_s=0" in message
    assert _run(lab, ledger) == 0
    assert len(ledger.messages()) == 1
    assert "waiting report" not in str(lab.kept()["waiting_report_failed"])


def test_a_p0_line_waiting_less_than_one_pass_is_not_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The pass may try lines side by side up to the ceiling's room (11 here), so how many of them it places for one
    # lane of floor room depends on thread timing.
    _one_at_a_time(monkeypatch)
    lab, ledger = _lab(tmp_path, running=29), _Ledger(tmp_path)
    _p0(lab, "q-2", waited_s=60)
    _p0(lab, "q-1", waited_s=60)
    assert _run(lab, ledger) == 0
    assert lab.kept()["placed"] == 1
    assert lab.sent == ["q-1"]  # q-2, a P0 line, was left waiting
    assert ledger.messages() == []


def test_a_closed_line_is_named_once_with_its_reason(tmp_path: Path) -> None:
    lab, ledger = _lab(tmp_path), _Ledger(tmp_path)
    lab.queue.enqueue_documents({"q-bad": "q-bad\tOMN-9\tomnimarket"})
    assert _run(lab, ledger) == 0
    (message,) = ledger.messages()
    assert "q-bad age=unknown reason=" in message
    assert "q-1 " not in message
    assert _run(lab, ledger) == 0
    assert len(ledger.messages()) == 1


def test_a_pass_that_places_nothing_names_every_waiting_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab, ledger = _lab(tmp_path), _Ledger(tmp_path)
    _no_host(lab, monkeypatch)
    assert _run(lab, ledger) == 0
    (message,) = ledger.messages()
    for lane in ("q-1", "q-2", "q-3"):
        assert f"{lane} age=unknown reason=" in message
    assert _run(lab, ledger) == 0
    assert len(ledger.messages()) == 1


def test_a_pass_at_the_floor_sends_nothing(tmp_path: Path) -> None:
    lab, ledger = _lab(tmp_path, running=30), _Ledger(tmp_path)
    assert _run(lab, ledger) == 0
    assert ledger.messages() == []


def test_a_failed_append_is_named_and_sent_by_the_next_pass(tmp_path: Path) -> None:
    lab, ledger = _lab(tmp_path), _Ledger(tmp_path)
    lab.queue.enqueue_documents({"q-bad": "q-bad\tOMN-9\tomnimarket"})
    ledger.fail.write_text("down", encoding="utf-8")
    assert _run(lab, ledger) == 0
    assert sorted(lab.sent) == ["q-1", "q-2", "q-3"]
    assert "append error" in str(lab.kept()["waiting_report_failed"])
    ledger.fail.unlink()
    assert _run(lab, ledger) == 0
    (message,) = ledger.messages()
    assert "q-bad " in message


def test_a_line_closed_by_a_pass_cut_before_its_report_is_named_by_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab, ledger = _lab(tmp_path), _Ledger(tmp_path)
    lab.queue.enqueue_documents({"q-bad": "q-bad\tOMN-9\tomnimarket"})

    def make(
        settings: lane_queue.ModelLaneQueueSettings, /
    ) -> Callable[[lane_queue.ModelLaneQueueLine], tuple[int, str]]:
        def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            raise _Killed

        return place

    with monkeypatch.context() as cut:
        cut.setattr(lab, "_make_placer", make)
        with pytest.raises(_Killed):
            _run(lab, ledger)
    assert (lab.queue.row("q-bad") or {})["state"] == "refused"
    assert ledger.messages() == []
    assert _run(lab, ledger, after_s=600) == 0
    (message,) = ledger.messages()
    assert "q-bad age=unknown reason=" in message
    assert _run(lab, ledger, after_s=1200) == 0
    assert len(ledger.messages()) == 1


def test_a_never_started_line_says_what_its_starts_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab, ledger = _lab(tmp_path), _Ledger(tmp_path)
    _answering(
        lab,
        monkeypatch,
        (75, "NOT-PLACED lane={lane} host=h1 exit=75: no host"),
        (0, "PLACED lane={lane} host=h1 snapshot=s steps=a,b"),
        (3, "PLACING lane={lane} host=h2 exit=3: the lane is still placing"),
    )
    # The first pass finds no host: that start is no send, and its answer is not among the two sends' answers.
    for after_s in (0, 1000, 2000, 3000):
        assert _run(lab, ledger, after_s=after_s) == 0
    said = (
        "never-started after 2 sends; starts answered "
        "exit=0 PLACED host=h1, exit=3 PLACING host=h2"
    )
    (status,) = [
        row
        for row in ledger.appended()
        if " | STATUS | lane=q-1 | state=queue-refused " in row
    ]
    assert f" | reason={said}" in status
    assert (lab.queue.row("q-1") or {})["reason"] == said
    (message,) = [row for row in ledger.messages() if "never-started" in row]
    assert f"q-1 age=unknown reason={said}" in message


def test_a_start_that_answered_nothing_is_said_to_have_answered_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab, ledger = _lab(tmp_path), _Ledger(tmp_path)
    _answering(lab, monkeypatch, (0, ""))
    for after_s in (0, 1000, 2000):
        assert _run(lab, ledger, after_s=after_s) == 0
    (message,) = ledger.messages()
    assert (
        "q-1 age=unknown reason=never-started after 2 sends; starts answered "
        "exit=0 with no output, exit=0 with no output"
    ) in message
