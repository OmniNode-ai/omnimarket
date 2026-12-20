# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Both board steps read through the one shared slot helper; the recorded 2026-11-20 tally no longer repeats (OMN-26241).

``shared_helper``: each step's source read goes through ``read_through_slot`` (a spy on each module's name sees the calls) and neither step
keeps slot logic of its own. ``missing_lookup_counted_separately``: the missing-workflow lookup counts apart, so ``misses`` counts only reads
of a source. ``recorded_tally``: the fixture is the publish log of 2026-11-20 (beta_board 2 source reads, 50 s; mvp_launch_reads 3 source
reads, 75 s, stores 0); the same sources, with the slot's run unfinished, read none in the second cycle and store.
"""

from __future__ import annotations

import inspect
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.models.model_source_read_cache import ModelSourceCacheKey
from omnimarket.nodes.node_beta_board_effect.handlers import adapter_beta_board_sources
from omnimarket.nodes.node_beta_board_effect.handlers.adapter_beta_board_sources import (
    refresh_probes,
)
from omnimarket.nodes.node_floor_simple_effect.handlers import mvp_launch_reads
from omnimarket.nodes.node_source_read_cache_effect.handlers import slot_read
from tests.nodes.node_beta_board_effect.support import NOW
from tests.nodes.node_beta_board_effect.test_probe_read_cache import (
    HOURLY,
    _runtime,
)
from tests.nodes.node_beta_board_effect.test_probe_read_cache import (
    Runner as BetaRunner,
)
from tests.nodes.node_floor_simple_effect.support import build_home
from tests.nodes.node_floor_simple_effect.test_mvp_launch_reads import RT
from tests.nodes.node_floor_simple_effect.test_mvp_launch_reads_cache import (
    BASE,
    SOURCES,
)
from tests.nodes.node_floor_simple_effect.test_mvp_launch_reads_cache import (
    Runner as MvpRunner,
)
from tests.nodes.node_floor_simple_effect.test_mvp_launch_reads_cache import (
    _refresh as mvp_refresh,
)
from tests.nodes.node_source_read_cache_effect.support import Clock, memory_reader

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "recorded_tally_20261120.txt"


def _recorded() -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        if not line.startswith("source-cache:"):
            continue
        cells = dict(part.split("=", 1) for part in line.split()[1:])
        out[cells["step"]] = {
            k: float(v) for k, v in cells.items() if k not in ("step", "backend", "off")
        }
    return out


def test_shared_helper_both_steps_read_through_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []
    real = slot_read.read_through_slot

    def spy(*args: Any, **kwargs: Any) -> object:
        calls.append(str(kwargs["source_id"]).split(":", 1)[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(adapter_beta_board_sources, "read_through_slot", spy)
    monkeypatch.setattr(mvp_launch_reads, "read_through_slot", spy)
    cache, _ = memory_reader()
    at = NOW + timedelta(minutes=2)
    runner = BetaRunner()
    runner.now = at
    refresh_probes(_runtime(HOURLY, HOURLY), tmp_path, at, runner, lambda: at, cache)
    mvp_refresh(build_home(tmp_path / "mvp"), MvpRunner(), BASE, cache)
    assert "beta-probe" in calls
    assert "mvp-runs" in calls


def test_shared_helper_neither_step_keeps_its_own_slot_logic() -> None:
    for module in (adapter_beta_board_sources, mvp_launch_reads):
        source = inspect.getsource(module)
        assert "SLOT_STAMP" not in source, (
            f"{module.__name__} keys reads by slot itself"
        )
        assert "cache.read(" not in source, (
            f"{module.__name__} calls its own cache.read"
        )


def test_missing_lookup_counted_separately() -> None:
    cache, _ = memory_reader()
    key = ModelSourceCacheKey(
        source_id="beta-probe-absent:r:w",
        params_digest=ModelSourceCacheKey.digest({"workflow": "w"}),
        revision="a" * 40,
    )
    assert cache.lookup(key, str, absent=True) is None
    assert cache.tally.misses == 0, "an absent-workflow lookup raised misses"
    assert cache.tally.absent_misses == 1
    cache.store(key, "x", str)
    assert cache.lookup(key, str, absent=True) == "x"
    assert cache.tally.hits == 0
    assert cache.tally.absent_hits == 1


def test_recorded_tally_beta_board_second_cycle_reads_no_source(tmp_path: Path) -> None:
    recorded = _recorded()["beta_board"]
    assert recorded["stores"] == 0
    assert recorded["source_reads"] == 2
    seconds_per_read = recorded["source_seconds"] / recorded["source_reads"]
    clock = Clock()
    cache, _ = memory_reader(clock)

    class Slow(BetaRunner):
        def __call__(self, argv: Any, timeout: Any) -> Any:
            clock.now += seconds_per_read
            return super().__call__(argv, timeout)

    runner = Slow(status="in_progress")
    rt = _runtime(HOURLY, HOURLY)
    at = NOW + timedelta(minutes=2)
    runner.now = at
    refresh_probes(rt, tmp_path, at, runner, lambda: at, cache)
    first = cache.tally.model_copy()
    second_at = at + timedelta(seconds=rt.probe_refresh_seconds + 1)
    runner.now = second_at
    reads = refresh_probes(rt, tmp_path, second_at, runner, lambda: second_at, cache)
    second_seconds = cache.tally.source_seconds - first.source_seconds
    assert first.stores > 0, "the first cycle stored nothing"
    assert cache.tally.source_reads == first.source_reads, (
        "the second cycle read a source"
    )
    assert second_seconds < 10
    assert all(r.pending for r in reads.reads if r.source_id.startswith("probe-"))


def test_recorded_tally_mvp_launch_reads_second_cycle_reads_no_source(
    tmp_path: Path,
) -> None:
    recorded = _recorded()["mvp_launch_reads"]
    assert recorded["stores"] == 0
    assert recorded["source_reads"] == 3
    clock = Clock()
    cache, _ = memory_reader(clock)
    home = build_home(tmp_path)
    runner = MvpRunner(status="in_progress")
    mvp_refresh(home, runner, BASE, cache)
    first_reads = cache.tally.source_reads
    assert first_reads == len(SOURCES)
    assert cache.tally.stores > 0
    document = mvp_refresh(
        home, runner, BASE + timedelta(seconds=RT.refresh_seconds + 1), cache
    )
    assert cache.tally.source_reads == first_reads, "the second cycle read a source"
    reads = cast("list[dict[str, Any]]", document["reads"])
    assert all(read["pending"] for read in reads)
