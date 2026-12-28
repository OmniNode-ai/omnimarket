# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One host, two lab work services, one of them marked: every reader reads the host draining (OMN-24489).

A host may run one lab work service per bus lane. Only the service on the lane the drain command travels on holds the mark; the
other one's advertisements are mirrored to the same topic without it. The two interleave, so a reader that takes only the newest
advertisement of a host sees the mark come and go. Each reader is judged here on the same window, whose newest advertisement
is the unmarked service's.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from click.testing import CliRunner

from omnimarket.lab_work import cli
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_host_drain_effect.adapters.stores import BusDrainStore
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_pool_place import (
    HandlerLabPoolPlace,
)
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    ModelLabPoolPlaceRequest,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.handler_pool_snapshot import (
    build_pool_snapshot,
    default_overlay,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_sources import (
    parse_advertisements,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models import (
    ModelHostAccounts,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 11, 7, 15, 0, tzinfo=UTC)
UNTIL = NOW + timedelta(hours=1)
CADENCE = 10
TWO_SERVICES = "example-host-a"
ONE_SERVICE = "example-host-b"

Ads = tuple[ModelHostCapacityAdvertisement, ...]


def _ad(
    seconds_ago: float, until: datetime | None = None, host: str = TWO_SERVICES
) -> ModelHostCapacityAdvertisement:
    mark = [] if until is None else [f"draining-until:{until:%Y-%m-%dT%H:%M:%SZ}"]
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=8,
        load1=0.1,
        mem_available_bytes=32 * 1024**3,
        tools=["git", *mark],
        max_units=4,
        advertised_at=NOW - timedelta(seconds=seconds_ago),
        cadence_seconds=CADENCE,
    )


def _window(until: datetime | None) -> Ads:
    """Two beats of each service: the marked service 16 s and 6 s ago, the unmarked one 11 s and 1 s ago."""
    return (_ad(16, until), _ad(11), _ad(6, until), _ad(1), _ad(3, host=ONE_SERVICE))


class _Heard:
    """The store's advertisement source and command publisher over one fixed window."""

    def __init__(self, ads: Ads) -> None:
        self._ads = tuple(sorted(ads, key=lambda ad: ad.advertised_at))

    def advertisements(self) -> Ads:
        return self._ads

    def invalidate(self) -> None:
        return None

    def publish(self, command: object) -> None:
        raise AssertionError("a read publishes nothing")


def _store(ads: Ads) -> BusDrainStore:
    return BusDrainStore(_Heard(ads), _Heard(ads), clock=lambda: NOW)


def _refused_as_draining(ads: Ads) -> bool:
    table = ModelLabHostsTable.model_validate(
        {
            "hosts": [
                {"name": name, "target": f"{name}.example", "available": True}
                for name in (TWO_SERVICES, ONE_SERVICE)
            ]
        }
    )
    placed = HandlerLabPoolPlace(table_source=lambda: table, down_hosts=tuple).handle(
        ModelLabPoolPlaceRequest(
            advertisements=ads, evaluated_at=NOW, only_host=TWO_SERVICES
        )
    )
    reasons = {v.host_name: v.reason for v in placed.verdicts}
    draining = reasons[TWO_SERVICES].startswith("draining")
    assert draining is (placed.decision is EnumPlacementDecision.REFUSED)
    return draining


def _snapshot_refuses_as_draining(ads: Ads) -> bool:
    snapshot, _rows = build_pool_snapshot(
        rows=(
            ModelLabHostRow.model_validate(
                {"name": TWO_SERVICES, "target": "a.example", "available": True}
            ),
        ),
        ads=ads,
        lanes={},
        accounts=(
            ModelHostAccounts(
                host=TWO_SERVICES, usable=("acct-a",), limited=(), unread_reason=None
            ),
        ),
        overlay=default_overlay(),
        read_at=NOW,
    )
    return (snapshot.readings[0].lane_admission_refusal or "").startswith("draining")


def _hosts_command(ads: Ads, monkeypatch: pytest.MonkeyPatch) -> Ads:
    """What ``lab-work hosts --json`` prints for the window: the text the pool snapshot reads."""

    class _Caller:
        def __init__(self, bus: object) -> None:
            self.topics = None

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

        async def collect(self, window: float) -> list[ModelHostCapacityAdvertisement]:
            return list(ads)

    @contextlib.asynccontextmanager
    async def _open(**_stated: object) -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(cli, "LabWorkCaller", _Caller)
    monkeypatch.setattr(cli, "open_lab_run_bus", _open)
    done = CliRunner().invoke(
        cli.lab_work_group, ["hosts", "--json", "--window", "1", "--bus", "inmemory"]
    )
    assert done.exit_code == 0, done.output
    return parse_advertisements(done.output)


def test_the_drain_store_reads_the_host_draining() -> None:
    store = _store(_window(UNTIL))
    assert store.is_draining(TWO_SERVICES) is True
    assert store.until_of(TWO_SERVICES) == UNTIL
    assert store.draining_hosts() == (TWO_SERVICES,)


def test_pool_placement_refuses_the_host_as_draining() -> None:
    assert _refused_as_draining(_window(UNTIL)) is True


def test_the_pool_snapshot_refuses_the_host_as_draining() -> None:
    assert _snapshot_refuses_as_draining(_window(UNTIL)) is True


def test_the_hosts_command_carries_the_mark_to_the_pool_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The snapshot reads this command's output, one advertisement per host, so the mark must be on that one."""
    printed = _hosts_command(_window(UNTIL), monkeypatch)
    assert [ad.host_name for ad in printed] == [TWO_SERVICES, ONE_SERVICE]
    assert printed[0].advertised_at == NOW - timedelta(seconds=1)
    assert _snapshot_refuses_as_draining(printed) is True


@pytest.mark.parametrize(
    "ads",
    [
        pytest.param(_window(None), id="no-service-carries-a-mark"),
        pytest.param(
            _window(NOW - timedelta(seconds=1)), id="the-mark-is-past-its-expiry"
        ),
        pytest.param(
            (_ad(21, UNTIL), _ad(11), _ad(6), _ad(1)),
            id="the-mark-is-older-than-two-beats",
        ),
        pytest.param(
            (_ad(16, UNTIL), _ad(6, NOW - timedelta(seconds=1)), _ad(1)),
            id="a-newer-mark-that-has-expired-replaces-an-older-one",
        ),
        pytest.param(
            (_ad(6), _ad(1), _ad(2, UNTIL, host=ONE_SERVICE)),
            id="the-mark-is-another-host's",
        ),
    ],
)
def test_failing_control_no_live_mark_of_this_host_reads_not_draining(
    ads: Ads, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(ads)
    assert store.is_draining(TWO_SERVICES) is False
    assert TWO_SERVICES not in store.draining_hosts()
    assert _refused_as_draining(ads) is False
    assert _snapshot_refuses_as_draining(ads) is False
    assert _snapshot_refuses_as_draining(_hosts_command(ads, monkeypatch)) is False
