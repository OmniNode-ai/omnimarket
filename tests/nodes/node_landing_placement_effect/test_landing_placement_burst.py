"""A host takes a bounded burst of workers inside one settle window, whatever one probe reading says (OMN-19998).

2026-10-11 06:42-06:46Z: the landing controller placed five fix workers on n14 inside one tick, n14 rose to load1 94-101 on 32
cores, and every lab host then refused lanes. Each worker re-probes under the placement lock and sees the earlier ones as
``placed``, but a worker placed seconds ago is in neither the one-minute load average nor ``mem_avail``: the probe of the next
worker still reads a healthy host, so only ``cap`` (16 on n14) bounded the burst. Offline: the probe is a fixed reading."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.nodes.node_landing_placement_effect.caller_loader import (
    fixture_spec,
)

SCRIPTS = (
    Path(__file__).resolve().parent.parent / "plugins/omni/skills/merge-drain/scripts"
)

BURST = 3
SETTLE_S = 120.0
# The reading every probe returns: a healthy 32-core host, load1 6, 60 GB free. A worker placed a moment ago changes none of it.
PROBE = "PROBE 32 6.00 62914560\nCOAUTHOR false\nLOGIN 1 1"


def load_module(filename: str) -> ModuleType:
    spec = fixture_spec(f"{filename}_burst_under_test", SCRIPTS / f"{filename}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


lp = load_module("landing_placement")
lf = load_module("landing_facts")
lwr = load_module("landing_worker_run")
real_read_pool = lp.read_pool


def pool(*names: str) -> list[Any]:
    rows = [
        {
            "name": n,
            "target": f"198.51.100.{i}",
            "engines": ["claude_sonnet", "claude_opus"],
            "cap": 16,
        }
        for i, n in enumerate(names, start=1)
    ]
    return lp.load_pool({"LANDING_POOL_HOSTS": json.dumps(rows)})


def stale_probe(argv: list[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, 0, PROBE, "")


@pytest.fixture
def placing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Workers placed through ``landing_worker_run.place`` against a pool whose probe never changes."""
    monkeypatch.setenv("LANDING_PLACEMENT_DIR", str(tmp_path / "placement"))
    monkeypatch.setattr(
        lwr.landing_placement,
        "read_pool",
        lambda hosts, **kw: real_read_pool(hosts, capture=stale_probe, **kw),
    )
    return tmp_path


def brief(lease_id: int) -> dict[str, Any]:
    return {
        "lease_id": lease_id,
        "brief": {"engine": "claude_sonnet", "lease_id": lease_id},
    }


def place_burst(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hosts: list[Any],
    n: int,
    first: int = 1,
) -> list[str | None]:
    monkeypatch.setattr(lwr.landing_placement, "load_pool", lambda _env=None: hosts)
    picks = []
    for lease_id in range(first, first + n):
        lease = tmp_path / f"lease-{lease_id}"
        lease.mkdir()
        pick = lwr.place(brief(lease_id), lease)
        picks.append(None if pick is None else pick.host.name)
    return picks


def test_one_reading_of_a_healthy_host_takes_a_bounded_burst_not_its_cap(
    placing: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RED before the budget: six workers started in one tick all land on n14 (cap 16, load1 6 of a 48 bar)."""
    picks = place_burst(placing, monkeypatch, pool("n14"), 6)
    assert picks == ["n14"] * BURST + [None] * (6 - BURST)
    refused = json.loads(
        (placing / "lease-4" / "placement.json").read_text(encoding="utf-8")
    )
    assert refused["host"] is None
    assert "BURST-BUDGET" in refused["skipped"]["n14"]


def test_a_burst_spills_to_the_next_host_and_stops_when_every_host_has_taken_its_budget(
    placing: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    picks = place_burst(placing, monkeypatch, pool("n14", "n11"), 2 * BURST + 1)
    assert sorted(p for p in picks if p) == ["n11"] * BURST + ["n14"] * BURST
    assert picks[-1] is None


def test_a_rerun_triage_is_placed_on_a_host_other_than_the_one_that_left_no_result(
    placing: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OMN-19998: the controller reruns a triage that ended with no result file once, with ``avoid_hosts`` naming the
    host it ran on; the host that left nothing is not offered even when it is the least loaded."""
    monkeypatch.setattr(
        lwr.landing_placement, "load_pool", lambda _env=None: pool("n14", "n11")
    )
    avoided = {**brief(1), "avoid_hosts": ["n14"]}
    for lease_id in (1, 2):
        lease = placing / f"lease-{lease_id}"
        lease.mkdir()
        pick = lwr.place({**avoided, "lease_id": lease_id}, lease)
        assert pick is not None
        assert pick.host.name == "n11"
        assert json.loads((lease / "placement.json").read_text(encoding="utf-8"))[
            "avoided"
        ] == ["n14"]


def test_the_avoided_host_is_used_when_it_is_the_only_host_in_the_pool(
    placing: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        lwr.landing_placement, "load_pool", lambda _env=None: pool("n14")
    )
    lease = placing / "lease-1"
    lease.mkdir()
    pick = lwr.place({**brief(1), "avoid_hosts": ["n14"]}, lease)
    assert pick is not None
    assert pick.host.name == "n14"


def test_the_budget_frees_when_the_placed_workers_have_settled_into_the_load_average(
    placing: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts = pool("n14")
    assert place_burst(placing, monkeypatch, hosts, BURST + 1) == ["n14"] * BURST + [
        None
    ]
    aged = (datetime.now(UTC) - timedelta(seconds=SETTLE_S + 5)).timestamp()
    for marker in (placing / "placement").glob("n14.*"):
        os.utime(marker, (aged, aged))
    assert place_burst(placing, monkeypatch, hosts, 1, first=10) == ["n14"]


def test_workers_that_have_settled_still_count_as_placed_and_never_as_a_burst(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "placement"
    now = datetime(2026, 10, 11, 7, 0, tzinfo=UTC)
    old, fresh, dead = (
        lp.mark(directory, "n14", i, pid)
        for i, pid in ((1, os.getpid()), (2, os.getpid()), (3, 999999))
    )
    stamp = (now - timedelta(seconds=SETTLE_S + 1)).timestamp()
    os.utime(old, (stamp, stamp))
    os.utime(fresh, (now.timestamp(), now.timestamp()))
    assert lp.placed_counts(directory) == {"n14": 2}
    assert lp.fresh_counts(directory, now=now) == {"n14": 1}
    assert not dead.exists()
    assert lp.fresh_counts(tmp_path / "absent", now=now) == {}


def test_the_budget_is_data_and_the_tick_policy_reads_it() -> None:
    assert (lp.PLACEMENT_BURST_PER_HOST, lp.PLACEMENT_SETTLE_S) == (BURST, SETTLE_S)
    host = pool("n14")[0]
    healthy = lp.Reading(
        host=host, cores=32, load1=6.0, mem_avail_gb=60.0, placed=BURST
    )
    assert healthy.slots > 0, (
        "with no fresh worker only the cap and the free capacity bound the host"
    )
    assert replace(healthy, fresh=BURST - 1).slots == healthy.slots, (
        "the budget is a count, never a discount"
    )
    burst = replace(healthy, fresh=BURST)
    assert burst.slots == 0
    assert burst.admission_refusal is None
    assert lf.policy_for(4474, pool=[healthy])["max_workers"] == BURST + healthy.slots
    assert lf.policy_for(4474, pool=[burst])["max_workers"] == BURST, (
        "the tick dispatches placed + free, and free is the budget"
    )
    assert lp.preflight_skips([burst], "claude_sonnet")["n14"].startswith(
        "BURST-BUDGET"
    )


def test_read_pool_charges_the_fresh_workers_of_each_host_and_the_description_keeps_them() -> (
    None
):
    host = pool("n14")[0]
    reading = real_read_pool(
        [host], placed={"n14": 4}, fresh={"n14": 2}, capture=stale_probe
    )[0]
    assert (reading.placed, reading.fresh) == (4, 2)
    assert "fresh=2" in reading.describe()
    assert "fresh=" not in replace(reading, fresh=0).describe()
    parsed = lp.Reading.from_description(host, reading.describe())
    assert parsed is not None
    assert parsed.fresh == 2
    assert parsed.slots == reading.slots
