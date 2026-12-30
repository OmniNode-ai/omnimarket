# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill keeps a line that declares a test run stored while no pool host admits a test unit (OMN-28167 AC142).

Every pass runs ``main``, the CronJob's own entry, with the real pool placement judge over a fixed host table and fixed
admission bars; only the advertisements, the queue's store, the ledger read and the runner are stand-ins.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from omnimarket.models.model_admit_bars import ModelAdmitBars
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelLaneRows,
)
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_pool_place import (
    HandlerLabPoolPlace,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import reading_of
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _Lab,
    _settings,
)

pytestmark = pytest.mark.unit

GB = 1024**3
TABLE = ModelLabHostsTable(
    hosts=tuple(ModelLabHostRow(name=n, target=n) for n in ("h-a", "h-b"))
)
BARS = ModelAdmitBars(
    max_load_per_core=1.0,
    max_cpu_psi=50.0,
    max_io_psi=50.0,
    max_swap_out_kb_s=1000.0,
    headroom_gb=4.0,
)
BRIEF = "\\nticket-criteria: OMN-{n}\\n> AC1: c -- falsifier: f\\nproves: AC1"
#: q-7 declares a test run, q-8 does not.
TEST_LINE = "q-7\tOMN-7\tomnimarket\tlab\t-\tread 7\\nlab-task: test-run{b}\tsonnet\n"
PLAIN_LINE = "q-8\tOMN-8\tomnimarket\tlab\t-\tfix 8{b}\tsonnet\n"
QUEUE = TEST_LINE.format(b=BRIEF.format(n=7)) + PLAIN_LINE.format(b=BRIEF.format(n=8))


def _ad(
    host: str,
    *,
    running: int = 0,
    slots: int = 2,
    tools: Sequence[str] = (),
    at: datetime = T0,
) -> ModelHostCapacityAdvertisement:
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=32,
        load1=1.0,
        mem_available_bytes=40 * GB,
        tools=["git", "uv", *tools],
        running_units=running,
        max_units=slots,
        advertised_at=at - timedelta(seconds=1),
        cadence_seconds=10,
    )


FULL = (_ad("h-a", running=2), _ad("h-b", running=2))
PAGED = (
    _ad("h-a", tools=("disk-watermark:page",)),
    _ad("h-b", tools=("disk-watermark:page",)),
)
ONE_PLACE = (_ad("h-a", running=2), _ad("h-b", running=1))


class _Pool(_Lab):
    """The pass's world with a pool: the advertisements heard, counted each time they are read."""

    def __init__(
        self,
        tmp_path: Path,
        ads: Sequence[ModelHostCapacityAdvertisement] | Exception,
        *,
        queue_text: str = QUEUE,
    ) -> None:
        super().__init__(tmp_path, settings=_settings())
        for lane in ("q-1", "q-2", "q-3"):
            assert self.queue.lease(lane, "seed")
            assert self.queue.complete(lane, "seed")
        self.queue.enqueue_documents(lane_queue.read_lines(queue_text))
        self.ads = ads
        self.reads = 0
        self.at = T0
        #: A lane whose newest TERMINAL reads as a crash, and when it ended.
        self.crash: tuple[str, datetime] | None = None

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        if self.crash is None:
            return super()._read_lanes(since, until)
        lane, ended = self.crash
        return ModelLaneRows(
            claimed=frozenset({lane}),
            running=frozenset(),
            claim_at={lane: ended - timedelta(minutes=1)},
            terminal_at={lane: ended},
            crashed=frozenset({lane}),
        )

    def _read_ads(self) -> Sequence[ModelHostCapacityAdvertisement]:
        self.reads += 1
        if isinstance(self.ads, Exception):
            raise self.ads
        return self.ads

    def run(self, floor: int = 30, ceiling: int = 40) -> int:
        return main(
            [
                "--state-dir",
                str(self.state),
                "--plans-today-dir",
                str(self.plans),
                "--min-lanes",
                str(floor),
                "--max-lanes",
                str(ceiling),
            ],
            store=self.store,
            environ={},
            read_lanes=self._read_lanes,
            settle_lanes=self._settle_lanes,
            make_placer=self._make_placer,
            now=lambda: self.at,
            read_advertisements=self._read_ads,
            place_judge=HandlerLabPoolPlace(
                table_source=lambda: TABLE,
                environ={},
                down_hosts=lambda: (),
                bars_source=lambda _env: BARS,
            ),
        )


@pytest.mark.parametrize(
    ("ads", "named"),
    [(FULL, "all 2 unit slots busy"), (PAGED, "disk watermark")],
)
def test_a_test_run_line_stays_stored_while_no_host_admits_a_test_unit(
    tmp_path: Path,
    ads: tuple[ModelHostCapacityAdvertisement, ...],
    named: str,
) -> None:
    pool = _Pool(tmp_path, ads)
    assert pool.run() == 0
    assert pool.sent == ["q-8"]
    row = pool.queue.row("q-7") or {}
    assert (row["state"], row["attempts"]) == ("released", 0)
    reason = str(row["reason"])
    assert reason.startswith("not taken: no pool host admits a test unit")
    assert named in reason
    assert "q-7" in pool.queue.pending()


def test_one_free_place_leases_the_test_run_line(tmp_path: Path) -> None:
    pool = _Pool(tmp_path, ONE_PLACE)
    assert pool.run() == 0
    assert sorted(pool.sent) == ["q-7", "q-8"]
    assert (pool.queue.row("q-7") or {}).get("state") == "done"


def test_a_line_held_for_a_test_place_is_leased_once_one_is_free(
    tmp_path: Path,
) -> None:
    pool = _Pool(tmp_path, FULL)
    assert pool.run() == 0
    assert "q-7" not in pool.sent
    pool.at = T0 + timedelta(minutes=10)
    pool.ads = (_ad("h-a", running=2, at=pool.at), _ad("h-b", running=1, at=pool.at))
    assert pool.run() == 0
    assert "q-7" in pool.sent


def test_a_crashed_test_run_line_is_not_sent_again_while_no_host_admits_a_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan step itself puts a crashed lane back on the queue and leases it, so it is judged there too."""
    pool = _Pool(tmp_path, ONE_PLACE)
    assert pool.run() == 0
    assert pool.sent.count("q-7") == 1
    pool.at = T0 + timedelta(minutes=10)
    pool.crash = ("q-7", T0 + timedelta(minutes=5))
    # A numbered send is put back only on a complete reading of its lane: here the claim and the crash.
    monkeypatch.setattr(
        fill,
        "stored_reader",
        lambda _queue: reading_of({"q-7"}, dict([pool.crash])),
    )
    pool.ads = (_ad("h-a", running=2, at=pool.at), _ad("h-b", running=2, at=pool.at))
    assert pool.run() == 0
    assert pool.sent.count("q-7") == 1
    row = pool.queue.row("q-7") or {}
    assert row["state"] == "released"
    assert str(row["reason"]).startswith("not taken: no pool host admits a test unit")


def test_unread_advertisements_keep_the_line_and_name_why(tmp_path: Path) -> None:
    pool = _Pool(tmp_path, OSError("no broker"))
    assert pool.run() == 0
    assert pool.sent == ["q-8"]
    assert str((pool.queue.row("q-7") or {})["reason"]) == (
        "not taken: no pool host admits a test unit: the capacity advertisements "
        "were not read (OSError: no broker)"
    )


def test_a_held_p0_line_names_the_test_places_and_not_another_holder(
    tmp_path: Path,
) -> None:
    queue_text = QUEUE.replace(
        "lab-task: test-run", "lab-task: test-run\\npriority: P0"
    )
    pool = _Pool(tmp_path, FULL, queue_text=queue_text)
    assert pool.run() == 0
    unplaced = [str(each) for each in cast("list[str]", pool.kept()["p0_unplaced"])]
    assert len(unplaced) == 1
    assert unplaced[0].startswith("q-7: not taken: no pool host admits a test unit")


def test_the_advertisements_are_not_read_when_no_line_declares_a_test_run(
    tmp_path: Path,
) -> None:
    pool = _Pool(tmp_path, FULL, queue_text=PLAIN_LINE.format(b=BRIEF.format(n=8)))
    assert pool.run() == 0
    assert pool.sent == ["q-8"]
    assert pool.reads == 0


def test_the_advertisements_are_read_once_for_a_whole_pass(tmp_path: Path) -> None:
    second = (
        TEST_LINE.format(b=BRIEF.format(n=7))
        .replace("q-7", "q-9")
        .replace("OMN-7", "OMN-9")
    )
    pool = _Pool(tmp_path, FULL, queue_text=QUEUE + second)
    assert pool.run() == 0
    assert pool.sent == ["q-8"]
    assert pool.reads == 1
