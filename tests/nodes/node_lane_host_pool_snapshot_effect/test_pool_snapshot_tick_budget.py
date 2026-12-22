# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A slow open-claims read no longer costs the whole snapshot (OMN-23664, parent OMN-23620).

Measured 2026-12-13: the open-claims read took about 60 s against the unit's 50 s run limit, so the unit killed the pass before it wrote
anything and no failure record named the cause; the fill refused 390 passes on a record that aged out (five whys fivewhys-1930, root
read slowness: the point lane query has no producer). The fixture holds the recorded read timings; the test runs them at a hundredth of
their length, with the tick budget scaled the same, so the pass is the real handler on the real clock, ordered as it was.

Golden: the open-claims read outlasts the tick budget, the snapshot is written from the advertisements, host table and accounts read,
the open-claims part is marked unread with its age, and one failure record names the slow step. Error: a slow advertisement or
accounts read ends in the typed failed event naming its step; a non-timeout answer error still fails. Failing controls: a pass whose
reads all answer in time writes the same snapshot with no failure record; the readers refuse the unread host, never read it as zero.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from omnibase_spi.contracts.services import (
    ModelLaneHostPoolReading,
    ModelLaneHostPoolRequest,
    ModelLaneHostPoolSnapshot,
)

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.adapter_snapshot_file import (
    SnapshotFloorPool,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.handler_pool_snapshot import (
    HandlerPoolSnapshot,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_ports import (
    InMemoryHostAccountsSource,
    InMemoryHostAdvertisementSource,
    InMemoryHostTableSource,
    InMemoryPoolSnapshotPublisher,
    InMemoryPoolSnapshotStore,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_refusals import (
    OPEN_CLAIMS_UNREAD_PREFIX,
    OPEN_CLAIMS_UNREAD_PROVENANCE,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.snapshot_errors import (
    PoolSnapshotSourceError,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models.model_pool_snapshot import (
    EnumPoolSnapshotFailureReason,
    EnumPoolSnapshotStatus,
    ModelHostAccounts,
    ModelPoolSnapshotFailedEvent,
    ModelPoolSnapshotResult,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.runtime_pool_snapshot import (
    parse_etime,
    process_elapsed_seconds,
)
from tests.nodes.node_lane_host_pool_snapshot_effect.pool_inputs import (
    T0,
    accounts,
    advertisement,
    clock,
    host_row,
    overlay,
    pool_request,
)

pytestmark = pytest.mark.unit

FIXTURE = json.loads(
    (
        Path(__file__).parent
        / "fixtures"
        / "pool_snapshot_tick_timings_2026-12-13.json"
    ).read_text(encoding="utf-8")
)
SCALE: float = FIXTURE["scale"]
READ_SECONDS: dict[str, float] = FIXTURE["read_seconds"]
BUDGET: float = FIXTURE["tick_budget_seconds"] * SCALE
WALL: float = FIXTURE["unit_run_timeout_seconds"] * SCALE


@pytest.fixture(autouse=True)
def _join_abandoned_reads() -> Iterator[None]:
    """Wait out the reads a pass abandoned: each writes a stderr line when it answers, into whatever test is then capturing."""
    yield
    for thread in threading.enumerate():
        if thread.name.startswith("pool-snapshot-"):
            thread.join(timeout=WALL * 20)
            assert not thread.is_alive(), f"{thread.name} outlived its test"


def _scaled(step: str) -> float:
    return READ_SECONDS[step] * SCALE


class SlowAdvertisements:
    """Answers after the recorded time of its step."""

    name = "advertisements-command"

    def __init__(
        self, ads: tuple[ModelHostCapacityAdvertisement, ...], delay: float
    ) -> None:
        self._ads = ads
        self._delay = delay

    def read_advertisements(self) -> tuple[ModelHostCapacityAdvertisement, ...]:
        time.sleep(self._delay)
        return self._ads


class SlowLanes:
    name = "ledger-open-claims"

    def __init__(self, counts: dict[str, int], delay: float) -> None:
        self._counts = counts
        self._delay = delay

    def running_lanes(self, now: datetime) -> dict[str, int]:
        time.sleep(self._delay)
        return self._counts


class SlowAccounts:
    name = "accounts-token-pool"

    def __init__(self, accs: tuple[ModelHostAccounts, ...], delay: float) -> None:
        self._accs = accs
        self._delay = delay

    def read_accounts(
        self, hosts: tuple[ModelLabHostRow, ...]
    ) -> tuple[ModelHostAccounts, ...]:
        time.sleep(self._delay)
        return self._accs


def _pass(
    *,
    ads_delay: float,
    lanes_delay: float,
    accounts_delay: float,
    store: InMemoryPoolSnapshotStore | None = None,
    publisher: InMemoryPoolSnapshotPublisher | None = None,
    at: datetime = T0,
) -> tuple[
    ModelPoolSnapshotResult,
    InMemoryPoolSnapshotStore,
    InMemoryPoolSnapshotPublisher,
    float,
]:
    """One real handler pass on the real clock with each far read taking the given seconds; the elapsed seconds come back."""
    store = InMemoryPoolSnapshotStore() if store is None else store
    publisher = InMemoryPoolSnapshotPublisher() if publisher is None else publisher
    h = HandlerPoolSnapshot(
        overlay=overlay().model_copy(update={"tick_budget_seconds": BUDGET}),
        advertisement_source=SlowAdvertisements(
            (
                advertisement("h1", advertised_at=at),
                advertisement("h2", advertised_at=at),
            ),
            ads_delay,
        ),
        host_table_source=InMemoryHostTableSource(
            (host_row("h1", cap=5), host_row("h2", cap=5))
        ),
        lanes_source=SlowLanes({"h1": 2, "h2": 1}, lanes_delay),
        accounts_source=SlowAccounts((accounts("h1"), accounts("h2")), accounts_delay),
        store=store,
        publisher=publisher,
        clock=clock(at),
    )
    started = time.monotonic()
    result = h.handle(pool_request())
    return result, store, publisher, time.monotonic() - started


def _failed_events(
    publisher: InMemoryPoolSnapshotPublisher,
) -> list[ModelPoolSnapshotFailedEvent]:
    return [
        event
        for topic, event in publisher.published
        if topic == overlay().failed_topic
        and isinstance(event, ModelPoolSnapshotFailedEvent)
    ]


def test_golden_the_recorded_open_claims_read_outlasts_the_wall_and_the_snapshot_is_still_written() -> (
    None
):
    result, store, publisher, elapsed = _pass(
        ads_delay=_scaled("advertisements"),
        lanes_delay=_scaled("open_claims"),
        accounts_delay=_scaled("accounts"),
    )
    # The pass ends inside the budget, before the unit's wall would have killed it with nothing written.
    assert elapsed < WALL * 5  # the stalled publish would have held it for ten walls
    assert elapsed >= BUDGET - 0.05
    assert result.status is EnumPoolSnapshotStatus.WRITTEN
    assert result.record is not None
    assert store.record is result.record
    assert OPEN_CLAIMS_UNREAD_PROVENANCE in result.record.provenance
    assert result.record.open_claims_read_at is None  # never read: no age to state
    by_host = {row.host: row for row in result.record.hosts}
    assert set(by_host) == {"h1", "h2"}
    for row in by_host.values():
        # The parts that were read are in the row; the host's free figure is withheld, not guessed from zero running lanes.
        assert row.accounts_usable == ("acct-a",)
        assert row.free_slots == 0
        assert row.refusal is not None
        assert row.refusal.startswith(OPEN_CLAIMS_UNREAD_PREFIX)
        assert "never read" in row.refusal
    assert result.record.free_slots_total == 0
    assert publisher.published[0][0] == overlay().snapshot_topic


def test_golden_one_failure_record_names_the_slow_step() -> None:
    result, _, publisher, _ = _pass(
        ads_delay=_scaled("advertisements"),
        lanes_delay=_scaled("open_claims"),
        accounts_delay=_scaled("accounts"),
    )
    assert result.status is EnumPoolSnapshotStatus.WRITTEN
    events = _failed_events(publisher)
    assert len(events) == 1
    assert events[0].reason is EnumPoolSnapshotFailureReason.LANES_UNREAD
    assert "slow step open-claims" in events[0].detail
    assert "tick budget" in events[0].detail
    assert "the snapshot was written from the parts read" in events[0].detail


def test_golden_the_unread_part_carries_the_age_of_the_claims_last_read() -> None:
    store = InMemoryPoolSnapshotStore()
    first, _, _, _ = _pass(
        ads_delay=0, lanes_delay=0, accounts_delay=0, store=store, at=T0
    )
    assert first.status is EnumPoolSnapshotStatus.WRITTEN
    # An hour later, past the open-claims bound, the read is slow.
    late = T0 + timedelta(hours=1)
    result, _, publisher, _ = _pass(
        ads_delay=0,
        lanes_delay=_scaled("open_claims"),
        accounts_delay=0,
        store=store,
        at=late,
    )
    assert result.record is not None
    assert result.record.open_claims_read_at == T0
    row = result.record.hosts[0]
    assert row.refusal is not None
    assert "last read 3600s ago" in row.refusal
    assert "last read 3600s ago" in _failed_events(publisher)[0].detail
    # The next pass does not mistake the unread record's zeros for claims that were read.
    third, _, _, _ = _pass(
        ads_delay=0,
        lanes_delay=_scaled("open_claims"),
        accounts_delay=0,
        store=store,
        at=late + timedelta(seconds=60),
    )
    assert third.record is not None
    assert third.record.open_claims_read_at == T0
    assert OPEN_CLAIMS_UNREAD_PROVENANCE in third.record.provenance


def test_golden_a_slow_open_claims_read_inside_the_last_good_bound_keeps_the_last_good_claims_and_still_names_the_step() -> (
    None
):
    store = InMemoryPoolSnapshotStore()
    _pass(ads_delay=0, lanes_delay=0, accounts_delay=0, store=store, at=T0)
    result, _, publisher, _ = _pass(
        ads_delay=0,
        lanes_delay=_scaled("open_claims"),
        accounts_delay=0,
        store=store,
        at=T0 + timedelta(seconds=60),
    )
    assert result.record is not None
    assert "last-good-open-claims" in result.record.provenance
    by_host = {row.host: row for row in result.record.hosts}
    assert by_host["h1"].running_lanes == 2
    assert by_host["h1"].refusal is None
    events = _failed_events(publisher)
    assert len(events) == 1
    assert "slow step open-claims" in events[0].detail
    assert "last good claims" in events[0].detail


def test_error_a_slow_advertisement_read_ends_in_the_typed_failure_naming_its_step() -> (
    None
):
    result, store, publisher, elapsed = _pass(
        ads_delay=_scaled("open_claims"), lanes_delay=0, accounts_delay=0
    )
    assert elapsed < WALL * 5  # the stalled publish would have held it for ten walls
    assert result.status is EnumPoolSnapshotStatus.FAILED
    assert result.failure_reason is EnumPoolSnapshotFailureReason.ADVERTISEMENTS_UNREAD
    assert "slow step advertisements" in result.failure_detail
    assert store.record is None
    assert len(_failed_events(publisher)) == 1


def test_error_a_slow_accounts_read_ends_in_the_typed_failure_naming_its_step() -> None:
    result, store, _, _ = _pass(
        ads_delay=0, lanes_delay=0, accounts_delay=_scaled("open_claims")
    )
    assert result.status is EnumPoolSnapshotStatus.FAILED
    assert result.failure_reason is EnumPoolSnapshotFailureReason.ACCOUNTS_UNREAD
    assert "slow step accounts" in result.failure_detail
    assert store.record is None


def test_failing_control_reads_inside_the_budget_write_the_same_snapshot_with_no_failure_record() -> (
    None
):
    result, store, publisher, elapsed = _pass(
        ads_delay=_scaled("advertisements"),
        lanes_delay=_scaled("advertisements"),
        accounts_delay=_scaled("accounts"),
    )
    assert elapsed < BUDGET
    assert result.status is EnumPoolSnapshotStatus.WRITTEN
    assert result.record is not None
    assert OPEN_CLAIMS_UNREAD_PROVENANCE not in result.record.provenance
    assert result.record.open_claims_read_at == T0
    by_host = {row.host: row for row in result.record.hosts}
    assert by_host["h1"].running_lanes == 2
    assert by_host["h1"].free_slots == 3
    assert by_host["h1"].refusal is None
    assert _failed_events(publisher) == []
    assert store.record is result.record


def test_failing_control_a_non_slow_open_claims_error_still_fails_and_writes_nothing() -> (
    None
):
    class Refused:
        name = "ledger-open-claims"

        def running_lanes(self, now: datetime) -> dict[str, int]:
            raise PoolSnapshotSourceError(
                "ledger open claims unread: read-command-exit-1"
            )

    store = InMemoryPoolSnapshotStore()
    h = HandlerPoolSnapshot(
        overlay=overlay(),
        advertisement_source=InMemoryHostAdvertisementSource((advertisement("h1"),)),
        host_table_source=InMemoryHostTableSource((host_row("h1"),)),
        lanes_source=Refused(),
        accounts_source=InMemoryHostAccountsSource((accounts("h1"),)),
        store=store,
        clock=clock(),
    )
    result = h.handle(pool_request())
    assert result.status is EnumPoolSnapshotStatus.FAILED
    assert result.failure_reason is EnumPoolSnapshotFailureReason.LANES_UNREAD
    assert store.record is None


def test_failing_control_the_floor_reads_an_open_claims_unread_host_as_an_unread_pool_never_zero_free_slots() -> (
    None
):
    result, _, _, _ = _pass(
        ads_delay=0, lanes_delay=_scaled("open_claims"), accounts_delay=0
    )
    assert result.record is not None
    rows = result.record.hosts

    class FromRecord:
        def read_pool(
            self, request: ModelLaneHostPoolRequest
        ) -> ModelLaneHostPoolSnapshot:
            return ModelLaneHostPoolSnapshot(
                readings=tuple(
                    ModelLaneHostPoolReading(
                        name=row.host,
                        target=row.host,
                        local=False,
                        engines=("claude_sonnet",),
                        lane_admission_refusal=row.refusal,
                        codex_refusal=None,
                        lane_slots=row.free_slots or 0,
                        lane_cap=row.declared_slots,
                        placed=row.running_lanes,
                        rank_free=1.0,
                        mem_avail_gb=8.0,
                        contributor=False,
                        bus_lane=None,
                        lane_ready=True,
                        lane_not_ready_reason=None,
                    )
                    for row in rows
                ),
                limited_hosts=(),
                auth_expired_hosts=(),
                codex_limited_hosts=(),
                launching_venv_hash=None,
            )

    with pytest.raises(FloorFillUnreadableError, match="open-claims-unread"):
        SnapshotFloorPool(cast("Any", FromRecord()), "claude_sonnet").free_slots()


def test_golden_the_budget_runs_from_the_process_start_not_the_handler_start() -> None:
    # The interpreter and the imports ate 7 to 15 s of the unit's 50 s limit before the first read began (measured 2026-12-13):
    # a pass whose process already spent most of the budget stops waiting for the reads at once.
    release_budget = BUDGET
    h = HandlerPoolSnapshot(
        overlay=overlay().model_copy(update={"tick_budget_seconds": release_budget}),
        advertisement_source=SlowAdvertisements(
            (advertisement("h1"),), _scaled("advertisements")
        ),
        host_table_source=InMemoryHostTableSource((host_row("h1", cap=5),)),
        lanes_source=SlowLanes({"h1": 1}, 0),
        accounts_source=SlowAccounts((accounts("h1"),), 0),
        clock=clock(),
        elapsed_before_seconds=release_budget - 0.05,
    )
    started = time.monotonic()
    result = h.handle(pool_request())
    assert time.monotonic() - started < _scaled("advertisements")
    assert result.status is EnumPoolSnapshotStatus.FAILED
    assert "slow step advertisements" in result.failure_detail


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("00:07", 7.0),
        ("  01:05\n", 65.0),
        ("02:03:04", 7384.0),
        ("3-00:00:01", 259201.0),
        ("", 0.0),
        ("not a time", 0.0),
        ("1:2:3:4", 0.0),
    ],
)
def test_the_ps_elapsed_time_is_read_in_seconds_and_a_misread_is_zero(
    text: str, seconds: float
) -> None:
    assert parse_etime(text) == seconds


def test_failing_control_the_elapsed_time_of_this_process_is_readable_and_never_negative() -> (
    None
):
    assert process_elapsed_seconds() >= 0.0
    assert process_elapsed_seconds(pid=2**22 + 12345) == 0.0


def test_golden_a_bus_that_stalls_on_publish_is_abandoned_and_the_snapshot_stays_written() -> (
    None
):
    release = time.monotonic()

    class StalledPublisher:
        def publish(self, topic: str, event: object) -> None:
            time.sleep(WALL * 10)

    store = InMemoryPoolSnapshotStore()
    h = HandlerPoolSnapshot(
        overlay=overlay().model_copy(
            update={"tick_budget_seconds": BUDGET, "publish_grace_seconds": 0.2}
        ),
        advertisement_source=SlowAdvertisements((advertisement("h1"),), 0),
        host_table_source=InMemoryHostTableSource((host_row("h1", cap=5),)),
        lanes_source=SlowLanes({"h1": 1}, 0),
        accounts_source=SlowAccounts((accounts("h1"),), 0),
        store=store,
        publisher=StalledPublisher(),
        clock=clock(),
    )
    result = h.handle(pool_request())
    elapsed = time.monotonic() - release
    # The snapshot is on the store before the publish; the publish is abandoned at the grace and ends the pass typed.
    assert store.record is not None
    assert result.status is EnumPoolSnapshotStatus.FAILED
    assert result.failure_reason is EnumPoolSnapshotFailureReason.PUBLISH_FAILED
    assert "publish" in result.failure_detail
    assert elapsed < WALL * 5  # the stalled publish would have held it for ten walls
