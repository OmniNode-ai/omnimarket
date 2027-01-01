# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A unit that fails while a host's failed-units alarm is open is posted and named as newly failed (OMN-28167)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.nodes.node_silent_failure_alarm_effect.host_condition_world import AlarmHost

pytestmark = pytest.mark.unit

OLD = "onex-adopt.service"
NEW = "onex-hygiene.service"


def _world(tmp_path: Path) -> tuple[AlarmHost, Path]:
    listing = tmp_path / "failed.txt"
    return AlarmHost(tmp_path, failed_units_command=("cat", str(listing))), listing


def _units(listing: Path, *names: str) -> None:
    listing.write_text(
        "".join(f"{name} loaded failed failed a timer\n" for name in names)
    )


def test_a_second_unit_posts_once_and_is_named_as_new(tmp_path: Path) -> None:
    host, listing = _world(tmp_path)
    _units(listing, OLD)
    host.tick()

    _units(listing, OLD, NEW)
    host.tick()
    host.tick()
    host.tick()

    posts = host.posts("FAILED UNITS")
    assert len(posts) == 2
    assert f"newly failed: {NEW}" in posts[1]
    assert "newly failed" not in posts[0]


def test_a_unit_that_is_running_again_for_one_tick_does_not_post_twice(
    tmp_path: Path,
) -> None:
    host, listing = _world(tmp_path)
    _units(listing, OLD, NEW)
    host.tick()

    for _ in range(3):
        _units(listing, OLD)
        host.tick()
        host.tick()
        _units(listing, OLD, NEW)
        host.tick()

    assert len(host.posts("FAILED UNITS")) == 1


def test_a_unit_that_recovered_and_failed_again_posts_again(tmp_path: Path) -> None:
    host, listing = _world(tmp_path)
    _units(listing, OLD, NEW)
    host.tick()

    _units(listing, OLD)
    for _ in range(3):
        host.tick()
    _units(listing, OLD, NEW)
    host.tick()

    posts = host.posts("FAILED UNITS")
    assert len(posts) == 2
    assert f"newly failed: {NEW}" in posts[1]


def test_an_episode_recorded_before_this_change_posts_its_units_once(
    tmp_path: Path,
) -> None:
    host, listing = _world(tmp_path)
    _units(listing, OLD)
    host.tick()
    state = host.options.delivery_state_file
    held = json.loads(state.read_text(encoding="utf-8"))
    del held["open"]["failed-units-host-one"]["units"]
    state.write_text(json.dumps(held), encoding="utf-8")

    _units(listing, OLD, NEW)
    host.tick()
    host.tick()

    assert len(host.posts("FAILED UNITS")) == 2


def test_units_that_cannot_be_read_neither_post_nor_forget(tmp_path: Path) -> None:
    host, listing = _world(tmp_path)
    _units(listing, OLD, NEW)
    host.tick()

    listing.unlink()
    for _ in range(4):
        host.tick()
    _units(listing, OLD, NEW)
    host.tick()

    assert len(host.posts("FAILED UNITS")) == 1


def test_a_new_unit_does_not_make_the_alarm_forget_one_that_is_running_again(
    tmp_path: Path,
) -> None:
    host, listing = _world(tmp_path)
    third = "onex-third.service"
    _units(listing, OLD, NEW)
    host.tick()

    _units(listing, OLD, third)
    host.tick()
    _units(listing, OLD, NEW, third)
    host.tick()

    assert len(host.posts("FAILED UNITS")) == 2


def test_a_lost_state_file_adopts_the_ledger_row_and_does_not_post_again(
    tmp_path: Path,
) -> None:
    host, listing = _world(tmp_path)
    _units(listing, OLD, NEW)
    host.tick()
    host.options.delivery_state_file.unlink()

    host.tick()
    host.tick()

    assert len(host.posts("FAILED UNITS")) == 1


@pytest.mark.parametrize(
    "units", [{OLD: "x", NEW: None}, ["a-list"], "text"], ids=["values", "list", "text"]
)
def test_a_damaged_record_of_posted_units_does_not_stop_the_tick(
    tmp_path: Path, units: object
) -> None:
    host, listing = _world(tmp_path)
    _units(listing, OLD, NEW)
    host.tick()
    state = host.options.delivery_state_file
    held = json.loads(state.read_text(encoding="utf-8"))
    held["open"]["failed-units-host-one"]["units"] = units
    state.write_text(json.dumps(held), encoding="utf-8")

    _units(listing, OLD)
    result = host.tick()

    assert "failed_units=" in result.summary
