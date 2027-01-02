# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The report asks the ownerless merge count once, with the facts as they stand, and publishes its answer (OMN-28682).

Each case runs the report's own command over invented rows and reads the result field and the printed line. The node's
handler is watched: the call count comes first in each test, so that each fails at its own assertion while nothing
answers.
"""

from __future__ import annotations

import importlib
import json
import re
import typing
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
    runtime_rsd_arm_outcomes as runtime,
)
from tests.nodes.first_naming_tick_harness import (
    MERGED_AT,
    NOW,
    Job,
    Pr,
    before,
    stamp,
    watcher_state,
)

pytestmark = pytest.mark.unit

HANDLER_MODULE = (
    "omnimarket.nodes.node_ownerless_merge_count_compute.handlers."
    "handler_ownerless_merge_count_compute"
)
#: Stands for "let the node answer".
REAL = object()


@dataclass
class Report:
    calls: list[Any]
    result: dict[str, Any]

    @property
    def field(self) -> object:
        return self.result["merged_without_owner"]

    @property
    def printed(self) -> str:
        (line,) = [
            x for x in self.result["lines"] if x.startswith("rsd versions verdict")
        ]
        (found,) = re.findall(r"merged_without_owner=([^\s;|]+)", line)
        return str(found)

    def merged(self) -> dict[str, str]:
        found = {}
        for version in ("control", "1.1", "2"):
            (line,) = [
                x for x in self.result["lines"] if x.startswith(f"rsd={version} ")
            ]
            found[version] = line.split(" merged_prs=")[1].split()[0]
        return found

    def changes(self) -> list[tuple[str, str]]:
        """The changes of the one call, in a fixed order."""
        (request,) = self.calls
        return sorted((str(c.merged_at), str(c.first_owner)) for c in request.changes)


def report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    jobs: Sequence[Job],
    prs: Sequence[Pr] | None,
    *,
    answer: object = REAL,
) -> Report:
    """One run of the report's command. ``prs`` None means no watcher state; ``answer`` replaces the node's."""
    calls: list[Any] = []
    try:
        module = importlib.import_module(HANDLER_MODULE)
    except ImportError:
        module = None
    if module is not None:
        handler = module.HandlerOwnerlessMergeCountCompute
        original = handler.handle
        result_type = typing.get_type_hints(original)["return"]

        def watched(self: Any, request: Any) -> Any:
            calls.append(request)
            if answer is REAL:
                return original(self, request)
            return result_type(ownerless_merges=answer)

        monkeypatch.setattr(handler, "handle", watched)

    rows = tmp_path / "rows.txt"
    lines = sorted((row for job in jobs for row in job.rows()), key=lambda r: r[:20])
    rows.write_text("\n".join(lines) + "\n", encoding="utf-8")
    argv = ["--rows", str(rows), "--covers-from", "2026-12-01T00:00:00Z"]
    argv += ["--now", stamp(NOW), "--json"]
    if prs is not None:
        watcher = tmp_path / "watcher.json"
        watcher.write_text(json.dumps(watcher_state(prs)), encoding="utf-8")
        argv += ["--watcher-state", str(watcher)]
    capsys.readouterr()
    assert runtime.main(argv) == 0
    return Report(calls=calls, result=json.loads(capsys.readouterr().out))


def claims(lane: str, version: str, number: int, ago: float = 500) -> Job:
    return Job(
        lane=lane,
        version=version,
        claimed=before(ago),
        claim_pr=f"omnimarket#{number}",
    )


def tied(number: int) -> list[Job]:
    """Two versions name the change at the same instant: nobody owns it."""
    return [claims(f"a-{number}", "2", number), claims(f"b-{number}", "1.1", number)]


def test_ownerless_merge_count_report_an_unread_state_is_asked_and_printed_unread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = report(tmp_path, monkeypatch, capsys, tied(1), None)
    assert len(run.calls) == 1
    assert run.calls[0].state_read is False
    assert run.changes() == [("None", "None")]
    assert run.field is None
    assert run.printed == "unread"


def test_ownerless_merge_count_report_no_named_change_is_still_asked_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    jobs = [Job(lane="names-nothing", version="2", claimed=before(500))]
    run = report(tmp_path, monkeypatch, capsys, jobs, [Pr(7)])
    assert len(run.calls) == 1
    assert run.calls[0].state_read is True
    assert run.calls[0].now == NOW
    assert run.changes() == []
    assert run.field == 0
    assert run.printed == "0"


def test_ownerless_merge_count_report_zero_stands_in_the_field_and_the_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    jobs = [claims("one", "2", 1), claims("two", "1.1", 2)]
    run = report(tmp_path, monkeypatch, capsys, jobs, [Pr(1), Pr(2)])
    assert len(run.calls) == 1
    assert run.field == 0
    assert run.printed == "0"


def test_ownerless_merge_count_report_two_stands_in_the_field_and_the_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    jobs = [*tied(1), *tied(2), claims("owned", "2", 3)]
    run = report(tmp_path, monkeypatch, capsys, jobs, [Pr(1), Pr(2), Pr(3)])
    assert len(run.calls) == 1
    assert run.field == 2
    assert run.printed == "2"
    assert run.merged() == {"control": "0", "1.1": "0", "2": "1"}


def test_ownerless_merge_count_report_one_record_for_each_named_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Change 1 is named by two jobs, 2 is tied, 3 is unknown to the watcher, 4 merges after now, 9 is named by none."""
    later = NOW + timedelta(seconds=1)
    earlier: datetime = MERGED_AT - timedelta(hours=1)
    jobs = [
        claims("first", "2", 1),
        claims("again", "1.1", 1, ago=100),
        *tied(2),
        claims("unknown", "1.1", 3),
        claims("future", "2", 4),
    ]
    prs = [Pr(1), Pr(2, merged=earlier), Pr(4, merged=later), Pr(9)]
    run = report(tmp_path, monkeypatch, capsys, jobs, prs, answer=0)
    assert len(run.calls) == 1
    assert run.changes() == sorted(
        [
            (str(MERGED_AT), "2"),
            (str(earlier), "None"),
            ("None", "1.1"),
            (str(later), "2"),
        ]
    )


@pytest.mark.parametrize(
    ("answer", "printed"), [(7, "7"), (None, "unread")], ids=["seven", "none"]
)
def test_ownerless_merge_count_report_publishes_the_answer_it_was_given(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: int | None,
    printed: str,
) -> None:
    """The report computes no count of its own: the one tied merge here would read 1."""
    run = report(tmp_path, monkeypatch, capsys, tied(1), [Pr(1)], answer=answer)
    assert len(run.calls) == 1
    assert run.field == answer
    assert run.printed == printed
