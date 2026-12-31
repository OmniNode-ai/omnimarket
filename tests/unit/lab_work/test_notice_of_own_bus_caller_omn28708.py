# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex lab-work run`` and ``hosts`` judge a host by the notice of their own bus only (OMN-28708).

The caller is on ``bus-one``. A notice marked ``bus-lane:bus-two`` is one that another bus's service sent and that
also arrives here. Every case runs the real command with the real placement; the pool's notices are scripted.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.unit.lab_work.own_bus_pool import OTHER, OWN, OwnBusPool, notice
from tests.unit.lab_work.waiting_pool import EPOCH

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

#: The times of the three notices of the first window.
OPENING = (1.0, 11.0, 21.0)


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> OwnBusPool:
    return OwnBusPool(monkeypatch, tmp_path)


def _with_a_newer_one(
    pool: OwnBusPool,
    order: str,
    own: dict[str, Any],
    newer: dict[str, Any],
    host: str = "host-a",
) -> None:
    """Each window notice of ``host``, and a second one stamped half a second later, in either order of arrival."""
    for at in OPENING:
        if order == "own_first":
            pool.says(at, host, **own)
            pool.says(at + 0.5, host, **newer)
        else:
            pool.says(at, host, stamped=at + 0.5, **newer)
            pool.says(at + 0.5, host, stamped=at, **own)


ORDERS = ("own_first", "own_last")


@pytest.mark.parametrize("order", ORDERS)
def test_a_free_own_host_is_used_though_a_newer_foreign_notice_says_full(
    pool: OwnBusPool, order: str
) -> None:
    _with_a_newer_one(pool, order, notice(OWN), notice(OTHER, full=True))

    outcome = pool.run()

    assert [s.host for s in pool.sent] == ["host-a"], outcome.result.output
    assert outcome.code == 3


@pytest.mark.parametrize("order", ORDERS)
def test_a_full_own_host_is_refused_though_a_newer_foreign_notice_says_free(
    pool: OwnBusPool, order: str
) -> None:
    _with_a_newer_one(pool, order, notice(OWN, full=True), notice(OTHER))

    outcome = pool.run()

    assert pool.sent == [], outcome.result.output
    assert outcome.code == 75


@pytest.mark.parametrize("wait", [None, 100])
def test_a_host_known_only_by_foreign_notices_is_unseen(
    pool: OwnBusPool, wait: int | None
) -> None:
    pool.opening("host-a", notice(OTHER, token="tok-other"))

    outcome = pool.run(wait=wait)

    assert pool.sent == [], outcome.result.output
    assert outcome.code == 69
    assert pool.settings.reads.count("lab_unit_wait_limits") == 0


@pytest.mark.parametrize("order", ORDERS)
def test_a_waiting_unit_carries_the_token_of_the_own_bus(
    pool: OwnBusPool, order: str
) -> None:
    _with_a_newer_one(
        pool, order, notice(OWN, token="tok-own"), notice(OTHER, token="tok-other")
    )

    outcome = pool.run(wait=100)

    assert pool.tokens == ["tok-own"], outcome.result.output


def test_unmarked_notices_alone_place_a_waiting_unit_without_a_token(
    pool: OwnBusPool,
) -> None:
    pool.opening("host-a", notice(token="tok-old"))

    outcome = pool.run(wait=100)

    assert [s.host for s in pool.sent] == ["host-a"], outcome.result.output
    assert pool.tokens == [None]


@pytest.mark.parametrize(
    ("caller", "words"),
    [
        (OWN, (OWN, OTHER)),
        (OWN, ("",)),
        (OWN, ("bus-one-2",)),
        ("bus-one-2", (OWN,)),
    ],
    ids=["two_words", "empty_word", "longer_lane_name", "shorter_lane_name"],
)
def test_a_notice_whose_lane_word_is_not_the_own_one_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caller: str,
    words: tuple[str, ...],
) -> None:
    pool = OwnBusPool(monkeypatch, tmp_path, lane=caller)
    pool.opening("host-a", notice(*words))

    outcome = pool.run()

    assert pool.sent == [], outcome.result.output
    assert outcome.code == 69


@pytest.mark.parametrize("first", [True, False], ids=["word_first", "word_last"])
def test_the_place_of_the_lane_word_among_the_tools_changes_nothing(
    pool: OwnBusPool, first: bool
) -> None:
    _with_a_newer_one(
        pool,
        "own_first",
        notice(OWN, lane_words_first=first),
        notice(OTHER, full=True, lane_words_first=first),
    )

    outcome = pool.run()

    assert [s.host for s in pool.sent] == ["host-a"], outcome.result.output


def test_a_caller_given_an_address_by_hand_uses_every_notice_as_today(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pool = OwnBusPool(monkeypatch, tmp_path, lane=None)
    _with_a_newer_one(pool, "own_first", notice(OWN), notice(OTHER, full=True))

    listed = pool.hosts()
    outcome = pool.run()

    assert [(ad["host_name"], ad["running_units"]) for ad in listed] == [("host-a", 1)]
    assert pool.sent == []
    assert outcome.code == 75


def test_a_caller_given_an_address_by_hand_sends_no_token_and_does_not_wait(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pool = OwnBusPool(monkeypatch, tmp_path, lane=None)
    pool.opening("host-a", notice(OWN, token="tok-own"))

    outcome = pool.run(wait=100)

    assert [s.host for s in pool.sent] == ["host-a"], outcome.result.output
    assert pool.tokens == [None]


@pytest.mark.parametrize("wait", [0, -5])
def test_a_full_own_host_with_no_positive_wait_never_reads_the_stored_ceiling(
    pool: OwnBusPool, wait: int
) -> None:
    pool.every("host-a", notice(OWN, full=True, token="tok-own"))

    outcome = pool.run(wait=wait)

    assert pool.sent == [], outcome.result.output
    assert outcome.code == 75
    assert "lab_unit_wait_limits" not in pool.settings.reads


def test_a_waiting_unit_is_never_sent_to_an_unmarked_host(pool: OwnBusPool) -> None:
    pool.every("host-a", notice(OWN, full=True, token="tok-own"))
    pool.every("host-b", notice(token="tok-old"))

    outcome = pool.run(wait=30)

    assert pool.sent == [], outcome.result.output
    assert outcome.code == 75


def test_a_waiting_unit_goes_to_the_marked_host_when_it_frees(
    pool: OwnBusPool,
) -> None:
    pool.every("host-a", notice(OWN, full=True, token="tok-own"), stop=31.0)
    pool.every("host-a", notice(OWN, token="tok-own"), start=41.0)
    pool.every("host-b", notice())

    outcome = pool.run(wait=100)

    assert [(s.at, s.host) for s in pool.sent] == [(41.0, "host-a")], (
        outcome.result.output
    )
    assert pool.tokens == ["tok-own"]


@pytest.mark.parametrize("wait", [0, -5, None])
def test_without_a_positive_wait_a_free_unmarked_host_is_used(
    pool: OwnBusPool, wait: int | None
) -> None:
    pool.opening("host-a", notice(OWN, full=True, token="tok-own"))
    pool.opening("host-b", notice(token="tok-old"))

    outcome = pool.run(wait=wait)

    assert [s.host for s in pool.sent] == ["host-b"], outcome.result.output
    assert pool.tokens == [None]
    assert "lab_unit_wait_limits" not in pool.settings.reads


def test_a_newer_unmarked_notice_after_a_marked_one_is_not_used(
    pool: OwnBusPool,
) -> None:
    pool.says(1.0, "host-a", **notice(OWN))
    pool.says(11.0, "host-a", **notice(OWN))
    pool.says(21.0, "host-a", **notice(full=True))

    outcome = pool.run()

    assert [s.host for s in pool.sent] == ["host-a"], outcome.result.output


def test_an_older_own_notice_that_arrives_late_beats_a_newer_unmarked_one(
    pool: OwnBusPool,
) -> None:
    pool.says(16.0, "host-a", **notice())
    pool.says(21.0, "host-a", stamped=11.0, **notice(OWN, full=True))

    outcome = pool.run()

    assert pool.sent == [], outcome.result.output
    assert outcome.code == 75


def test_an_unmarked_full_host_that_frees_is_not_waited_for(pool: OwnBusPool) -> None:
    pool.every("host-a", notice(full=True), stop=31.0)
    pool.every("host-a", notice(), start=41.0)

    outcome = pool.run(wait=100)

    assert pool.sent == [], outcome.result.output
    assert outcome.code == 75
    assert outcome.ended_at == 22.0
    assert "lab_unit_wait_limits" not in pool.settings.reads


def test_a_free_foreign_notice_wakes_nothing_and_the_free_own_one_is_sent_to_once(
    pool: OwnBusPool,
) -> None:
    pool.every("host-a", notice(OWN, full=True, token="tok-own"), stop=41.0)
    pool.says(25.0, "host-a", **notice(OTHER, token="tok-other"))
    pool.says(35.0, "host-a", **notice(OTHER, token="tok-other"))
    pool.every("host-a", notice(OWN, token="tok-own"), start=45.0)

    outcome = pool.run(wait=100)

    assert [(s.at, s.host) for s in pool.sent] == [(45.0, "host-a")], (
        outcome.result.output
    )
    assert pool.tokens == ["tok-own"]
    judged = {stamp for seen in pool.judged for stamp in seen.values()}
    assert not judged & {EPOCH + timedelta(seconds=s) for s in (25.0, 35.0)}


@pytest.mark.parametrize(
    ("stamp", "placed"),
    [(2.1, True), (2.0, True), (1.9, False)],
    ids=["just_inside_the_age_bound", "at_the_age_bound", "just_past_the_age_bound"],
)
def test_an_unmarked_notice_places_an_ordinary_unit_only_inside_the_age_bound(
    pool: OwnBusPool, stamp: float, placed: bool
) -> None:
    pool.says(3.0, "host-a", stamped=stamp, **notice())

    outcome = pool.run()

    assert bool(pool.sent) is placed, outcome.result.output


def test_hosts_shows_the_own_notice_though_a_newer_unmarked_one_is_heard(
    pool: OwnBusPool,
) -> None:
    _with_a_newer_one(pool, "own_first", notice(OWN), notice(full=True))

    listed = pool.hosts()

    assert [(ad["host_name"], ad["running_units"]) for ad in listed] == [("host-a", 0)]


def test_hosts_on_the_other_bus_shows_only_that_bus(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pool = OwnBusPool(monkeypatch, tmp_path, lane=OTHER)
    _with_a_newer_one(pool, "own_last", notice(OTHER, full=True), notice(OWN))
    pool.opening("host-b", notice(OWN))

    listed = pool.hosts()

    assert [(ad["host_name"], ad["running_units"]) for ad in listed] == [("host-a", 1)]


def test_a_notice_that_cannot_be_read_changes_no_answer(pool: OwnBusPool) -> None:
    pool.opening("host-a", notice(OWN))
    pool.says(5.0, "host-b", cores="not a number")
    pool.says(15.0, "host-a", **{**notice(OTHER, full=True), "unknown_field": 1})

    outcome = pool.run()

    assert [s.host for s in pool.sent] == ["host-a"], outcome.result.output
