# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host with a failed service unit posts one message for the host, and one when none is failed (OMN-26619 AC14)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.nodes.node_silent_failure_alarm_effect.host_condition_world import AlarmHost

pytestmark = pytest.mark.unit


def _units(host: AlarmHost, listing: Path, *names: str) -> None:
    listing.write_text(
        "".join(f"{name} loaded failed failed a timer\n" for name in names)
    )


def test_two_failed_units_are_one_message_until_none_is_failed(tmp_path: Path) -> None:
    listing = tmp_path / "failed.txt"
    host = AlarmHost(tmp_path, failed_units_command=("cat", str(listing)))
    _units(host, listing, "onex-a.service", "onex-b.service")

    first = host.tick()

    assert "failed_units=FAILED" in first.summary
    assert len(host.posts("FAILED UNITS")) == 1
    assert (
        "host-one: 2 failed service unit(s): onex-a.service, onex-b.service"
        in (host.posts("FAILED UNITS")[0])
    )

    host.tick()
    _units(host, listing, "onex-a.service")
    host.tick()
    assert len(host.posts("FAILED UNITS")) == 1, "still the same episode"
    assert host.posts("RECOVERED") == []

    _units(host, listing)
    for _ in range(6):
        host.tick()

    assert len(host.posts("RECOVERED failed-units-host-one")) == 1
    assert len(host.posts("FAILED UNITS")) == 1


def test_an_unreadable_unit_table_raises_and_recovers_nothing(tmp_path: Path) -> None:
    host = AlarmHost(tmp_path, failed_units_command=("false",))

    result = host.tick()

    assert "failed_units=UNKNOWN" in result.summary
    assert any("failed units could not be read" in each for each in result.warnings)
    assert host.posts("FAILED UNITS") == []


def test_a_host_with_no_unit_command_reads_nothing(tmp_path: Path) -> None:
    host = AlarmHost(tmp_path)

    assert "failed_units" not in host.tick().summary


def test_a_unit_failing_inside_the_open_episode_raises_once_naming_it(
    tmp_path: Path,
) -> None:
    listing = tmp_path / "failed.txt"
    host = AlarmHost(tmp_path, failed_units_command=("cat", str(listing)))
    # Nine units sort ahead of the new one, past the eight the finding lists.
    early = [f"onex-a{n}.service" for n in range(9)]
    _units(host, listing, *early)
    host.tick()

    _units(host, listing, *early, "onex-z-disk-watch.service")
    for _ in range(3):
        host.tick()

    posts = host.posts("FAILED UNITS")
    assert len(posts) == 2
    assert "onex-z-disk-watch.service" in posts[1]
    rows = host.ledger.read_text(encoding="utf-8").splitlines()
    raised = [row for row in rows if "class=failed-units-host-one" in row]
    assert len(raised) == 2
    assert "onex-z-disk-watch.service" in raised[1]


def test_a_unit_that_is_mid_run_at_one_tick_does_not_raise_again(
    tmp_path: Path,
) -> None:
    listing = tmp_path / "failed.txt"
    host = AlarmHost(tmp_path, failed_units_command=("cat", str(listing)))
    _units(host, listing, "onex-a.service", "onex-b.service")
    host.tick()

    _units(host, listing, "onex-a.service")
    host.tick()
    _units(host, listing, "onex-a.service", "onex-b.service")
    host.tick()
    assert len(host.posts("FAILED UNITS")) == 1

    # A raise while b is mid-run must not drop b from what this episode already named.
    _units(host, listing, "onex-a.service", "onex-c.service")
    host.tick()
    _units(host, listing, "onex-a.service", "onex-b.service", "onex-c.service")
    host.tick()
    assert len(host.posts("FAILED UNITS")) == 2


def test_an_open_episode_that_recorded_no_names_raises_once_not_every_tick(
    tmp_path: Path,
) -> None:
    listing = tmp_path / "failed.txt"
    host = AlarmHost(tmp_path, failed_units_command=("cat", str(listing)))
    _units(host, listing, "onex-a.service")
    host.tick()
    # An episode opened before names were recorded: empty hosts, and a ledger row that names none.
    state = host.options.delivery_state_file
    held = json.loads(state.read_text(encoding="utf-8"))
    held["open"]["failed-units-host-one"]["hosts"] = []
    state.write_text(json.dumps(held), encoding="utf-8")

    for _ in range(4):
        host.tick()

    assert len(host.posts("FAILED UNITS")) == 2


def test_a_lost_state_file_does_not_post_the_same_units_again(
    tmp_path: Path,
) -> None:
    listing = tmp_path / "failed.txt"
    host = AlarmHost(tmp_path, failed_units_command=("cat", str(listing)))
    _units(host, listing, "onex-a.service", "onex-b.service")
    host.tick()

    # The ledger row of the first message is all that is left of the episode.
    host.options.delivery_state_file.unlink()
    host.tick()

    assert len(host.posts("FAILED UNITS")) == 1


def test_the_first_message_of_an_episode_calls_no_unit_newly_named(
    tmp_path: Path,
) -> None:
    listing = tmp_path / "failed.txt"
    host = AlarmHost(tmp_path, failed_units_command=("cat", str(listing)))
    _units(host, listing, "onex-a.service")

    host.tick()

    assert "not yet named" not in host.posts("FAILED UNITS")[0]
    assert "not yet named" not in host.ledger.read_text(encoding="utf-8")
