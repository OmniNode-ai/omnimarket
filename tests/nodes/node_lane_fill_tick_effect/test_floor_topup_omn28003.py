# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass places up to the open places and counts the lanes ended since the previous pass (OMN-28003 AC11, OMN-24873).

Every test but one runs ``main`` twice over one queue store; the second reads lane rows in which some lanes ended
between the two. The ended count feeds the floor step's shortfall; it no longer bounds the room.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.lane_settlement import (
    ModelLaneEnding,
    ModelLaneSettlement,
    ModelOpenClaim,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _Lab,
    _one_at_a_time,
    _settings,
)

pytestmark = pytest.mark.unit

LATER = T0 + timedelta(minutes=10)


class _Rows(_Lab):
    """A lab whose lane rows, endings and clock the test sets for each pass."""

    def __init__(self, tmp_path: Path, *, ceiling: int = 40) -> None:
        super().__init__(tmp_path, settings=_settings(ceiling=ceiling))
        self.live: tuple[str, ...] = ()
        self.ended: dict[str, datetime] = {}
        self.local_ended: dict[str, datetime] = {}
        self.endings: tuple[str, ...] = ()

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        claimed_at = T0 - timedelta(hours=1)
        names = (*self.live, *self.ended, *self.endings)
        return ModelLaneRows(
            claimed=frozenset(names),
            running=frozenset((*self.live, *self.endings)),
            terminal_at={**self.ended, **self.local_ended},
            remote_claims=tuple(
                ModelOpenClaim(
                    lane=n, at=claimed_at, host="lab", run=f"run-{n}", ticket=""
                )
                for n in names
            ),
        )

    def _settle_lanes(self, lanes: ModelLaneRows, /) -> ModelLaneSettlement:
        return ModelLaneSettlement(
            live=len(self.live),
            running=frozenset(self.live),
            endings=tuple(
                ModelLaneEnding(lane=n, run=f"run-{n}", outcome="died", row="row")
                for n in self.endings
            ),
        )

    def tick(
        self, at: datetime, *, floor: int, ceiling: int = 40, dry: bool = False
    ) -> dict[str, object]:
        code = main(
            [
                "--state-dir",
                str(self.state),
                "--plans-today-dir",
                str(self.plans),
                "--min-lanes",
                str(floor),
                "--max-lanes",
                str(ceiling),
                *(["--dry-run"] if dry else []),
            ],
            store=self.store,
            environ={},
            read_lanes=self._read_lanes,
            settle_lanes=self._settle_lanes,
            make_placer=self._make_placer,
            now=lambda: at,
            deliver_alarm=lambda *_a, **_k: None,
        )
        assert code == 0
        return self.kept()


@pytest.fixture(autouse=True)
def _ordered(monkeypatch: pytest.MonkeyPatch) -> None:
    _one_at_a_time(monkeypatch)


def _lanes(*names: str) -> tuple[str, ...]:
    return names


def test_lanes_ended_since_previous_pass_are_added_to_the_shortfall(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Rows(tmp_path)
    lab.live = _lanes("a", "b", "c")
    assert lab.tick(T0, floor=3, ceiling=3)["room"] == 0
    lab.live = _lanes("a", "b")
    lab.ended = {"c": T0 + timedelta(minutes=4)}
    capsys.readouterr()
    kept = lab.tick(LATER, floor=3, ceiling=5, dry=True)
    assert (kept["running"], kept["ended"], kept["room"]) == (2, 1, 3)
    assert " ended=1" in capsys.readouterr().out


def test_room_for_lanes_ended_since_previous_pass_never_passes_the_ceiling(
    tmp_path: Path,
) -> None:
    lab = _Rows(tmp_path)
    lab.live = _lanes("a", "b", "c")
    lab.tick(T0, floor=3, ceiling=4)
    lab.live = _lanes("a", "b")
    lab.ended = {n: T0 + timedelta(minutes=4) for n in ("c", "d", "e", "f")}
    kept = lab.tick(LATER, floor=3, ceiling=4)
    assert (kept["ended"], kept["room"], kept["placed"]) == (4, 2, 2)


def test_lanes_ended_since_previous_pass_are_replaced_at_the_floor(
    tmp_path: Path,
) -> None:
    """A count that reads exactly at the floor still fills every open place."""
    lab = _Rows(tmp_path)
    lab.live = _lanes("a", "b", "c")
    lab.tick(T0, floor=3, ceiling=3)
    lab.ended = {n: T0 + timedelta(minutes=4) for n in ("d", "e")}
    kept = lab.tick(LATER, floor=3, ceiling=5)
    assert (kept["running"], kept["ended"], kept["room"], kept["placed"]) == (
        3,
        2,
        2,
        2,
    )


def test_floor_30_running_30_and_7_ended_since_previous_pass_gives_room_for_7(
    tmp_path: Path,
) -> None:
    """The reading of 2026-12-26 14:02Z: this pass took room 0, and the next one read 18 running."""
    lab = _Rows(tmp_path)
    lab.live = tuple(f"live-{n}" for n in range(30))
    lab.tick(T0, floor=30, ceiling=37)
    lab.ended = {f"ended-{n}": T0 + timedelta(minutes=4) for n in range(7)}
    # A dry run reads the room before the one-worker test queue bounds how many lines can start in time.
    kept = lab.tick(LATER, floor=30, ceiling=37, dry=True)
    assert (kept["running"], kept["ended"], kept["room"]) == (30, 7, 7)


def test_over_the_floor_by_more_than_ended_since_previous_pass_places_nothing(
    tmp_path: Path,
) -> None:
    """Only a count at the ceiling leaves no place, whatever the floor."""
    lab = _Rows(tmp_path)
    lab.live = _lanes("a", "b", "c", "d")
    lab.tick(T0, floor=2, ceiling=4)
    lab.ended = {"e": T0 + timedelta(minutes=4)}
    kept = lab.tick(LATER, floor=2, ceiling=4)
    assert (kept["ended"], kept["room"], kept["placed"]) == (1, 0, 0)


def test_only_lanes_ended_since_previous_pass_and_counted_as_running_add_room(
    tmp_path: Path,
) -> None:
    lab = _Rows(tmp_path)
    lab.live = _lanes("a", "b", "c")
    lab.tick(T0, floor=3, ceiling=3)
    lab.live = _lanes("a", "b")
    lab.ended = {"old": T0 - timedelta(minutes=4)}
    lab.local_ended = {"a-subagent": T0 + timedelta(minutes=4)}
    kept = lab.tick(LATER, floor=3, ceiling=3)
    assert (kept["ended"], kept["room"]) == (0, 1)


def test_the_first_pass_has_nothing_ended_since_previous_pass(tmp_path: Path) -> None:
    lab = _Rows(tmp_path)
    lab.live = _lanes("a", "b")
    lab.ended = {"c": T0 - timedelta(minutes=4)}
    kept = lab.tick(T0, floor=3, ceiling=3)
    assert (kept["ended"], kept["room"]) == (0, 1)


def test_an_ending_this_pass_wrote_counts_once_as_ended_since_previous_pass(
    tmp_path: Path,
) -> None:
    lab = _Rows(tmp_path)
    lab.live = _lanes("a", "b", "c", "d")
    lab.tick(T0, floor=4, ceiling=4)
    lab.live = _lanes("a", "b", "c")
    lab.endings = _lanes("d")
    first = lab.tick(LATER, floor=4, ceiling=4)
    assert (first["ended"], first["room"]) == (1, 1)
    # The TERMINAL that pass wrote is stamped after it read, and the next pass reads it.
    lab.endings = ()
    lab.ended = {"d": LATER + timedelta(seconds=30)}
    second = lab.tick(LATER + timedelta(minutes=10), floor=4, ceiling=4)
    assert (second["ended"], second["room"]) == (0, 1)


def test_a_dry_run_leaves_the_mark_of_lanes_ended_since_previous_pass(
    tmp_path: Path,
) -> None:
    lab = _Rows(tmp_path)
    lab.live = _lanes("a", "b", "c")
    lab.tick(T0, floor=3, ceiling=3)
    lab.live = _lanes("a", "b")
    lab.ended = {"c": T0 + timedelta(minutes=4)}
    dry = lab.tick(LATER, floor=3, ceiling=3, dry=True)
    assert (dry["ended"], dry["room"]) == (1, 1)
    real = lab.tick(LATER + timedelta(minutes=1), floor=3, ceiling=3)
    assert (real["ended"], real["room"]) == (1, 1)


def test_top_up_at_the_floor_with_an_empty_queue_counts_no_pass_under_and_stores_no_line(
    tmp_path: Path,
) -> None:
    """The room the ended lanes open at the floor is no shortfall: the floor step stores nothing and counts no pass."""
    lab = _Rows(tmp_path)
    lab.live = _lanes("a", "b", "c")
    lab.tick(T0, floor=3)
    lab.ended = {n: T0 + timedelta(minutes=4) for n in ("d", "e")}
    for at in (LATER, LATER + timedelta(minutes=10)):
        kept = lab.tick(at, floor=3)
        floor = kept["floor"]
        assert isinstance(floor, dict)
        assert (floor["passes_under"], floor["stored"]) == (0, [])
