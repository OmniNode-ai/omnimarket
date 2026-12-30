# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: rows at one instant give one answer, and an old crash is read as a crash.

Through the real plan, launch and by-lane reader.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice import (
    PLACED,
    T0,
    _Lab,
    _row,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_repairs import (
    _Record,
)

pytestmark = pytest.mark.unit

_AT = T0 + timedelta(seconds=60)
_LATER = T0 + timedelta(seconds=1200)
_CRASH = " | outcome=unknown | ended status=crashed exit=1"
_DONE = " | outcome=done"


def _status(cells: str) -> dict[str, str]:
    return _row("STATUS", "q-a", _AT, cells)


_HOST = _status(" | status=no-host | exit=75 | host=h1 | the host is full")
_RUNNER = _status(" | status=intake-refused | exit=1 | host=none | REFUSED X-CODE line")
_OTHER_HOST = _status(" | status=busy | exit=75 | host=h2 | the host is full")


def _sent(tmp_path: Path, answer: tuple[int, str] | None) -> _Record:
    tmp_path.mkdir(parents=True, exist_ok=True)
    lab = _Lab()
    lab.answer = answer
    lab.run("run-1")
    lab.answer = PLACED
    return _Record(lab, tmp_path)


def _passed(record: _Record, rows: list[dict[str, str]], **more: Any) -> str:
    """One pass long after the send; everything it left, as bytes."""
    record.lab.ledger = rows
    record.lab.at(1200)
    record.pass_("run-2", **more)
    kept = {k: v for k, v in record.lab.row().items() if k != "lease"}
    return json.dumps(
        [record.lab.sent, kept, record.lab.queue.document("q-a"), record.lab.owed],
        sort_keys=True,
        default=str,
    )


@pytest.mark.parametrize("answer", [PLACED, None])
@pytest.mark.parametrize(
    "rows",
    [(_HOST, _RUNNER), (_HOST, _OTHER_HOST)],
    ids=["host-and-runner", "two-hosts"],
)
def test_missing_claim_sends_nothing_twice_on_two_proofs_of_one_instant(
    tmp_path: Path,
    answer: tuple[int, str] | None,
    rows: tuple[dict[str, str], ...],
) -> None:
    one = _passed(_sent(tmp_path / "one", answer), [*rows])
    other = _passed(_sent(tmp_path / "other", answer), [*reversed(rows)])
    assert one == other
    sent, row = json.loads(one)[:2]
    assert sent == ["q-a"]
    assert row["start"] == "unresolved"
    assert row["held_reason"]


@pytest.mark.parametrize("answer", [PLACED, None])
def test_missing_claim_sends_nothing_twice_and_one_proof_told_twice_is_one(
    tmp_path: Path, answer: tuple[int, str] | None
) -> None:
    once = _passed(_sent(tmp_path / "once", answer), [_HOST])
    twice = _passed(_sent(tmp_path / "twice", answer), [_HOST, _HOST])
    assert json.loads(once)[0] == ["q-a", "q-a"]
    # One answer that hands a row twice may stand in for a row that never came: it is no reading.
    assert json.loads(twice)[0] == ["q-a"]
    assert json.loads(twice)[1]["held_reason"]


def test_missing_claim_sends_nothing_twice_on_two_sources_of_one_instant(
    tmp_path: Path,
) -> None:
    said = "status=intake-refused exit=2\nREFUSED SITE-UNDECLARED the line"
    held = _passed(
        _sent(tmp_path / "differ", None),
        [_HOST],
        runner_refused={"q-a": (_AT, 2, said)},
    )
    assert json.loads(held)[0] == ["q-a"]
    assert json.loads(held)[1]["held_reason"]
    # The same proof from the lookback and from the reading counts once.
    same = _passed(
        _sent(tmp_path / "same", None),
        [_HOST],
        host_state={"q-a": (_AT, "no-host")},
    )
    assert json.loads(same)[0] == ["q-a", "q-a"]


def test_missing_claim_sends_nothing_twice_when_an_answer_hands_a_claim_twice(
    tmp_path: Path,
) -> None:
    claim = _row("CLAIM", "q-a", T0 + timedelta(seconds=10), " | run=r1")
    proof = _row(
        "STATUS",
        "q-a",
        T0 + timedelta(seconds=30),
        " | status=no-host | exit=75 | host=h1 | full",
    )
    end = _row("TERMINAL", "q-a", _AT, _DONE)
    once = _passed(_sent(tmp_path / "once", None), [claim, proof, end])
    twice = _passed(_sent(tmp_path / "twice", None), [claim, claim, proof, end])
    assert json.loads(once)[1]["start"] == "started"
    assert json.loads(twice)[0] == ["q-a"]
    assert json.loads(twice)[1]["start"] == "unresolved"


def test_missing_claim_sends_nothing_twice_on_two_claims_of_one_instant(
    tmp_path: Path,
) -> None:
    rows = [
        _row("CLAIM", "q-a", _AT, " | run=r1"),
        _row("CLAIM", "q-a", _AT, " | run=r2"),
    ]
    one = _passed(_sent(tmp_path / "one", None), [*rows])
    other = _passed(_sent(tmp_path / "other", None), [*reversed(rows)])
    assert one == other
    assert json.loads(one)[1]["start"] == "started"


@pytest.mark.parametrize("answer", [PLACED, None])
def test_missing_claim_sends_nothing_twice_on_two_ends_of_one_instant(
    tmp_path: Path, answer: tuple[int, str] | None
) -> None:
    rows = [
        _row("TERMINAL", "q-a", _AT, _CRASH),
        _row("TERMINAL", "q-a", _AT, _DONE),
    ]
    results = []
    for name, ordered in (("one", rows), ("other", rows[::-1])):
        record = _sent(tmp_path / name, answer)
        results.append(_passed(record, [*ordered], crashed={"q-a": _AT}))
    assert results[0] == results[1]
    sent, row = json.loads(results[0])[:2]
    assert sent == ["q-a"]
    assert row["held_reason"]
