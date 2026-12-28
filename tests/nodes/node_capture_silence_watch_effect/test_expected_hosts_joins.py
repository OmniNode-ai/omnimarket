# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dry run and send run of the same invented data, each in its own process (OMN-28247)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.nodes.node_capture_silence_watch_effect.join_runner import (
    drive,
    evaluation_of,
    intents_of,
)
from tests.nodes.node_capture_silence_watch_effect.support import (
    Database,
    check_sends,
    hosts,
)

pytestmark = pytest.mark.unit

LISTED = hosts(("harbor-finch", "harbor-finch.local"), ("quartz-heron",))


def _data() -> Database:
    return (
        Database()
        .hook(("tally-wren", 10), ("harbor-finch.local", 259200))
        .ledger(("ledger-writer", 5))
    )


def _without_correlation(payload: dict[str, Any]) -> dict[str, Any]:
    text = payload["text"].split("\ncorrelation_id=")[0]
    return {
        "channel": payload["channel"],
        "text": text,
        "key": payload["idempotency_key"],
    }


def test_expected_host_is_never_forgotten_in_dry_and_send_runs(
    tmp_path: Path,
) -> None:
    database = _data()
    dry = drive(tmp_path, "dry", database.dsn, LISTED)
    sent = drive(tmp_path, "send", database.dsn, LISTED)

    assert (dry["resolutions"], dry["producers"], dry["sends"]) == (0, 0, [])
    assert (dry["connects"], sent["connects"]) == (0, 0)
    assert (dry["code"], sent["code"]) == (2, 2)
    intents = intents_of(dry)
    check_sends(evaluation_of(dry), intents)

    sends = [(topic, payload) for topic, payload in sent["sends"]]
    assert sent["producers"] == len(sends)
    evaluation = evaluation_of(sent)
    check_sends(evaluation, sends)
    assert [
        (v.actor, str(v.state))
        for v in evaluation.verdicts
        if getattr(v, "expected", False)
    ] == [
        ("harbor-finch", "SILENT"),
        ("quartz-heron", "NO_EVENT"),
    ]
    assert sorted(t for t, _ in intents) == sorted(t for t, _ in sends)
    assert evaluation_of(dry).verdicts == evaluation.verdicts
    assert evaluation_of(dry).deliveries == evaluation.deliveries
    assert [_without_correlation(p) for t, p in intents if "slack-publish" in t] == [
        _without_correlation(p) for t, p in sends if "slack-publish" in t
    ]
    assert len(evaluation.deliveries) == 2


@pytest.mark.parametrize(("age", "code"), [(10, 0), (20000, 2)], ids=["clean", "alarm"])
def test_expected_host_is_never_forgotten_exit_codes(
    tmp_path: Path, age: int, code: int
) -> None:
    database = (
        Database()
        .hook(("tally-wren", 10), ("harbor-finch", age))
        .ledger(("ledger-writer", 5))
    )
    assert (
        drive(tmp_path, "dry", database.dsn, hosts(("harbor-finch",)))["code"] == code
    )


@pytest.mark.parametrize(
    "listed", [None, [], hosts(("a",), ("a",))], ids=["unset", "empty", "twice"]
)
def test_expected_list_must_be_read_or_the_run_exits_three(
    tmp_path: Path, listed: list[dict[str, Any]] | None
) -> None:
    run = drive(tmp_path, "dry", _data().dsn, listed)
    assert run["code"] == 3
    assert not [v for v in evaluation_of(run).verdicts if str(v.state) == "NO_EVENT"]


@pytest.mark.parametrize("store_mode", ["unset", "raise", "doc"])
def test_expected_list_must_be_read_or_a_stale_source_run_exits_three(
    tmp_path: Path, store_mode: str
) -> None:
    """A stale source stays STALE and alarms; only the unread list makes the run end failed."""
    database = Database().hook(("tally-wren", 5000)).ledger(("ledger-writer", 5))
    # "doc" with no hosts is the empty list
    run = drive(tmp_path, "dry", database.dsn, [], store_mode=store_mode)
    source = next(
        v
        for v in evaluation_of(run).verdicts
        if v.source_id == "hook_events" and v.scope == "source"
    )
    assert str(source.state) == "STALE"
    assert "capture_expected_hosts" in (source.error or "")
    assert [d.published for d in evaluation_of(run).deliveries] == [True]
    assert run["code"] == 3, "a run with an unread list did not end failed"


def test_expected_host_is_never_forgotten_spellings_and_window_through_the_cli(
    tmp_path: Path,
) -> None:
    database = (
        Database()
        .hook(
            ("Harbor-Finch", 200000),
            ("HF.local", 90000),
            ("harbor-finch", 100000),
            ("HARBOR-FINCH", 30),
            ("edge-host", 86400),
            ("twice-host", 86900),
            ("twice-host", 86400),
            ("twice-host", 300),
        )
        .ledger(("ledger-writer", 5))
    )
    run = drive(tmp_path, "dry", database.dsn, hosts(("Harbor-Finch", "HF.local")))
    assert [
        (v.actor, str(v.state), v.age_seconds, v.expected)
        for v in evaluation_of(run).verdicts
        if v.source_id == "hook_events" and v.scope == "actor"
    ] == [
        ("HARBOR-FINCH", "FRESH", 30.0, False),
        ("Harbor-Finch", "SILENT", 90000.0, True),
        ("twice-host", "FRESH", 300.0, False),
    ]
