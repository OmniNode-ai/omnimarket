# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The duplicate guard reads its claims with one ``open-claims`` point read and no ``rows`` read (OMN-26387).

``rows`` is not a point kind of the work-ledger query, so each ``rows`` read waits in the answerer's one shared window-read queue,
whose consumer lag stood over its ceiling when three lanes ended with a branch and no pull request (``PR-DUPLICATE-GUARD
unchecked``, claims read exit 69 after 121.6 s). The point query ``open-claims`` answers the same live set from the state table.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.handlers.rules_ledger_claims import claim_lane, live_claims
from omnimarket.handlers.scm import scm_cli
from omnimarket.models.model_ledger_claims_read import ModelLedgerClaimsReadConfig
from omnimarket.nodes.node_pr_duplicate_snapshot_effect.handlers.ledger_claims_read import (
    load_ledger_read_config,
    read_claims_text,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError
from tests.helpers.fake_ledger_rows import FakeLedgerRows, render_open_claims
from tests.unit.handlers.scm.test_scm_duplicate_guard import (
    CAUSE,
    LANE,
    World,
    _row,
    invoke,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    built = World(tmp_path)
    monkeypatch.setenv("ONEX_PR_WATCHER_STATE", str(built.state))
    monkeypatch.setenv("ONEX_SCM_CLONE_ROOT", str(built.root))
    monkeypatch.chdir(built.lane)
    return built


OTHER = "cause-core-0010"
QUIET_HOURS = 0.75


class RecordingReader:
    """Answers from a recorded ledger window and keeps the name of every read it was asked."""

    def __init__(self, window: Sequence[str], calls: list[str], fail: int = 0) -> None:
        self.window = window
        self.calls = calls
        self.fail = fail

    def rows(
        self,
        *,
        reader: str,
        window_hours: int,
        kinds: Sequence[str] = (),
        lanes: Sequence[str] = (),
    ) -> tuple[str, ...]:
        self.calls.append("rows")
        return tuple(self.window)

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        self.calls.append("open_claims")
        if len(self.calls) <= self.fail:
            raise LedgerReadError("timed out")
        return render_open_claims(self.window)


def config() -> ModelLedgerClaimsReadConfig:
    """The node contract's own declared read."""
    return load_ledger_read_config()


def window() -> list[str]:
    """A recorded ledger window: a live claim on the cause, a lane that went quiet, a lane that ended, and our own claim."""
    return [
        _row(100 * 60, "CLAIM", OTHER, CAUSE, "pr=omnibase_core#2159", "fix"),
        _row(10, "STATUS", OTHER, "working"),
        _row(180, "CLAIM", "quiet-0100", CAUSE, "fix"),
        _row(30, "CLAIM", "done-lane", CAUSE, "fix"),
        _row(10, "TERMINAL", "done-lane", "outcome=merged"),
        _row(5, "CLAIM", LANE, CAUSE, "mine"),
    ]


def test_a_claims_read_makes_one_open_claims_read_and_no_rows_read() -> None:
    calls: list[str] = []

    read_claims_text(lambda _wait: RecordingReader(window(), calls), config())

    assert calls == ["open_claims"]


def test_a_failed_open_claims_read_is_asked_once_more_and_then_refuses() -> None:
    calls: list[str] = []

    with pytest.raises(LedgerReadError):
        read_claims_text(
            lambda _wait: RecordingReader(window(), calls, fail=2), config()
        )

    assert calls == ["open_claims", "open_claims"]


def test_an_answer_with_no_heading_is_no_read_of_the_ledger() -> None:
    class Headless(RecordingReader):
        def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
            return ()

    with pytest.raises(LedgerReadError, match="heading"):
        read_claims_text(lambda _wait: Headless([], []), config())


def test_the_open_claim_rendering_gives_the_live_claims_of_the_recorded_window() -> (
    None
):
    now = datetime.now(UTC) + timedelta(seconds=1)
    recorded = live_claims("\n".join(window()), now, QUIET_HOURS)

    rendered = live_claims(
        read_claims_text(lambda _wait: RecordingReader(window(), []), config()),
        now,
        QUIET_HOURS,
    )

    assert sorted(claim_lane(row) or "" for row in rendered) == sorted(
        claim_lane(row) or "" for row in recorded
    )
    assert {claim_lane(row) for row in rendered} == {OTHER, LANE}
    other = next(row for row in rendered if claim_lane(row) == OTHER)
    assert CAUSE in other
    assert "pr=omnibase_core#2159" in other


def test_a_lane_quiet_for_more_than_three_quarters_of_an_hour_holds_no_live_claim() -> (
    None
):
    now = datetime.now(UTC) + timedelta(hours=1)

    rendered = live_claims(
        read_claims_text(lambda _wait: RecordingReader(window(), []), config()),
        now,
        QUIET_HOURS,
    )

    assert rendered == ()


@pytest.mark.parametrize(
    ("rows", "verdict"),
    [
        (
            [
                _row(5, "CLAIM", OTHER, CAUSE, "pr=omnibase_core#2159", "fix"),
                _row(5, "CLAIM", LANE, CAUSE, "mine"),
            ],
            "adopt",
        ),
        ([_row(5, "CLAIM", LANE, CAUSE, "mine")], "clear"),
    ],
)
def test_the_duplicate_verdict_is_the_same_through_the_point_read(
    world: World, ledger_rows: FakeLedgerRows, rows: list[str], verdict: str
) -> None:
    world.lane_branch("src/metrics.py", 15)
    ledger_rows.lines = rows

    result = invoke(world.check_args())

    answer = json.loads(result.stdout)
    if verdict == "adopt":
        assert result.exit_code == scm_cli.EXIT_DUPLICATE, result.output
        assert answer["adopt_lane"] == OTHER
        assert answer["adopt_pr"] == "omnibase_core#2159"
    else:
        assert result.exit_code == 0, result.output
        assert answer["state"] == "clear"
    assert ledger_rows.calls == []
    assert len(ledger_rows.point_calls) == 1


def test_a_failed_open_claims_read_ends_the_check_unchecked(
    world: World, ledger_rows: FakeLedgerRows
) -> None:
    world.lane_branch("src/metrics.py", 15)
    ledger_rows.error = "reader pr-duplicate-guard-claims exited 69: timed out"

    result = invoke(world.check_args())

    assert result.exit_code == scm_cli.EXIT_LOCAL_UNANSWERED
    assert json.loads(result.stdout)["state"] == "unchecked"
