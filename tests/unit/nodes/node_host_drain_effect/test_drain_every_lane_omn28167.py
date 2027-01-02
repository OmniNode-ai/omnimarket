# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28167 AC120: a host that serves on two bus lanes is drained on both, or the drain does not read as done.

Two in-memory buses carry two lanes, each with a ``LabWorkHost`` of the same host name, as two serve units of one host
do. The verb's further lane is opened through ``open_sync_bus``, which the test points at the second bus.
"""

from __future__ import annotations

import json
import sys
import tomllib
from collections.abc import Mapping
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.handlers.emission_sink import InMemoryEmissionSink
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.nodes.node_host_drain_effect import runtime_host_drain as cli
from omnimarket.nodes.node_host_drain_effect.adapters.bus_drain import (
    BusAdvertisementSource,
    SyncBus,
)
from omnimarket.nodes.node_host_drain_effect.adapters.fakes import (
    FixedLaneSource,
    LoopbackBus,
)
from omnimarket.nodes.node_host_drain_effect.adapters.stores import InMemoryDrainStore
from omnimarket.nodes.node_host_drain_effect.handlers.handler_drain_lane_stores import (
    EveryLaneDrainStore,
    EveryLaneSource,
    HandlerDrainLaneStores,
)
from omnimarket.nodes.node_host_drain_effect.handlers.handler_host_drain import (
    HandlerHostDrain,
)
from omnimarket.nodes.node_host_drain_effect.models.model_host_drain import (
    EnumDrainOp,
    EnumDrainOutcome,
    ModelHostDrainRequest,
)
from omnimarket.nodes.node_host_drain_effect.overlay import (
    ModelDrainBusSettings,
    ModelHostDrainOverlay,
    load_example_overlay,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
    draining_until_from_tools,
)

from .conftest import clock
from .test_seam_verb_to_host_advertisement import HOST, WINDOW, _fleet, _overlay

pytestmark = pytest.mark.unit

OTHER = "lane-b"


class _DeafStore(InMemoryDrainStore):
    """A lane whose serve never takes the mark: the write returns and the read finds nothing."""

    def set_draining(self, host_name: str, draining: bool, **_: object) -> None:
        return None


def _two_lane_overlay() -> ModelHostDrainOverlay:
    base = _overlay()
    assert base.bus is not None
    block = ModelDrainBusSettings.model_validate(
        {
            **base.bus.model_dump(),
            "kind": "kafka",
            "lane": "lane-a",
            "also_lanes": [OTHER],
        }
    )
    return base.model_copy(update={"bus": block})


def _marked(sync: SyncBus) -> bool:
    source = BusAdvertisementSource(sync, window_seconds=WINDOW, cache_seconds=0)
    ads = [ad for ad in source.advertisements() if ad.host_name == HOST]
    assert ads
    return draining_until_from_tools(ads[-1].tools) is not None


@pytest.mark.parametrize("also", [True, False])
def test_drain_marks_the_serve_of_every_declared_lane(
    also: bool,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the second lane declared its serve takes the mark; undeclared, the same serve never does."""
    overlay = _two_lane_overlay() if also else _overlay()
    with _fleet([]) as (first, _), _fleet([]) as (second, _):

        def open_other(
            lane_overlay: ModelHostDrainOverlay, environ: Mapping[str, str]
        ) -> SyncBus:
            assert lane_overlay.bus is not None
            assert lane_overlay.bus.lane == OTHER
            return second

        monkeypatch.setattr(cli, "open_sync_bus", open_other)
        environ = {overlay.emission.home_env: str(tmp_path)}
        argv = ["drain", "--host", HOST]
        code = cli.run(
            lane_stores=HandlerDrainLaneStores(),
            argv=argv,
            overlay=overlay,
            environ=environ,
            sync_bus=first,
        )
        assert code == 0
        assert json.loads(capsys.readouterr().out)["draining"] is True
        assert _marked(first)
        assert _marked(second) is also

        if also:
            argv = ["undrain", "--host", HOST]
            assert (
                cli.run(
                    lane_stores=HandlerDrainLaneStores(),
                    argv=argv,
                    overlay=overlay,
                    environ=environ,
                    sync_bus=first,
                )
                == 0
            )
            assert not _marked(first)
            assert not _marked(second)


def _handler(
    overlay: ModelHostDrainOverlay,
    store: InMemoryDrainStore,
    other: InMemoryDrainStore,
    sink: InMemoryEmissionSink,
    lanes: FixedLaneSource,
) -> HandlerHostDrain:
    return HandlerHostDrain(
        overlay.drain,
        store=EveryLaneDrainStore(stores=(store, other), clock=clock),
        lanes=lanes,
        sink=sink,
        clock=clock,
        backend="in_memory",
    )


def test_a_lane_that_does_not_take_the_mark_fails_the_drain_and_is_named(
    overlay: ModelHostDrainOverlay,
    store: InMemoryDrainStore,
    sink: InMemoryEmissionSink,
    lanes: FixedLaneSource,
) -> None:
    handler = _handler(overlay, store, _DeafStore(clock=clock), sink, lanes)
    result = handler.handle(ModelHostDrainRequest(op=EnumDrainOp.DRAIN, host_name=HOST))
    assert result.outcome is EnumDrainOutcome.FAILED
    assert result.failure_code == overlay.drain.codes.readback_failed

    status = handler.handle(
        ModelHostDrainRequest(op=EnumDrainOp.STATUS, host_name=HOST)
    )
    assert status.draining is False
    assert status.safe is False


def test_a_mark_on_one_lane_only_admits_no_start(
    overlay: ModelHostDrainOverlay,
    store: InMemoryDrainStore,
    sink: InMemoryEmissionSink,
    lanes: FixedLaneSource,
) -> None:
    other = InMemoryDrainStore(clock=clock)
    other.set_draining(
        HOST, True, reason="t", at=clock(), until=clock().replace(year=2027)
    )
    handler = _handler(overlay, store, other, sink, lanes)
    result = handler.handle(
        ModelHostDrainRequest(op=EnumDrainOp.CHECK_START, host_name=HOST)
    )
    assert result.outcome is EnumDrainOutcome.FAILED
    assert result.failure_code == overlay.drain.codes.readback_failed
    assert result.admitted is not True


@pytest.mark.parametrize(
    "block",
    [
        {"kind": "kafka", "lane": "lane-a", "also_lanes": ["lane-a"]},
        {"kind": "kafka", "lane": "lane-a", "also_lanes": ["lane-b", "lane-b"]},
        {"kind": "inmemory", "also_lanes": ["lane-b"]},
    ],
)
def test_overlay_refuses_a_further_lane_that_is_not_another_lane(
    block: dict[str, object],
) -> None:
    timing = {"window_seconds": 1, "cache_seconds": 0, "timeout_seconds": 1}
    with pytest.raises(ValidationError):
        ModelDrainBusSettings.model_validate({**block, **timing})


@pytest.mark.parametrize(
    ("own_units", "other_units", "other_lanes", "count"),
    [
        # Only the further lane's serve is busy.
        (0, 3, [], 3),
        # Each serve counts its own units; a lane scope both serves read on the host is one lane.
        (2, 3, ["drain-fix"], 6),
        # The further lane's serve did not read the host's lanes: unreadable, never zero.
        (0, 0, None, None),
        (0, 0, [], 0),
    ],
)
def test_drain_and_status_count_what_the_serve_of_every_lane_runs(
    own_units: int,
    other_units: int,
    other_lanes: list[str] | None,
    count: int | None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A host is safe to power down only when the serve of every declared lane runs nothing."""
    declared = _two_lane_overlay()
    assert declared.bus is not None
    # One window per lane serves a command's reads; a write makes the next read listen again.
    overlay = declared.model_copy(
        update={"bus": declared.bus.model_copy(update={"cache_seconds": 60.0})}
    )
    own_lanes = ["drain-fix"] if other_lanes == ["drain-fix"] else []
    with (
        _fleet(own_lanes, units=own_units) as (first, _),
        _fleet(other_lanes, units=other_units) as (second, _),
    ):
        monkeypatch.setattr(cli, "open_sync_bus", lambda *_: second)
        for verb in ("drain", "status"):
            code = cli.run(
                lane_stores=HandlerDrainLaneStores(),
                argv=[verb, "--host", HOST],
                overlay=overlay,
                environ={overlay.emission.home_env: str(tmp_path)},
                sync_bus=first,
            )
            result = json.loads(capsys.readouterr().out)
            assert code == 0
            assert result["draining"] is True
            assert result["lanes_running"] == count
            assert result["safe"] is (count == 0)
            line = result["status_line"]
            assert line.endswith(": SAFE to power down") is (count == 0)
            assert ("[drain-fix]" in line) is (other_lanes == ["drain-fix"])


def test_status_listens_once_per_lane_with_a_cache_shorter_than_a_window(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lanes are read one after another, so one lane's reading outlives the windows of the others."""
    declared = _two_lane_overlay()
    assert declared.bus is not None
    overlay = declared.model_copy(
        update={"bus": declared.bus.model_copy(update={"cache_seconds": WINDOW / 2})}
    )
    listens: list[BusAdvertisementSource] = []
    listen = BusAdvertisementSource._listen

    async def counted(
        source: BusAdvertisementSource,
    ) -> list[ModelHostCapacityAdvertisement]:
        listens.append(source)
        return await listen(source)

    monkeypatch.setattr(BusAdvertisementSource, "_listen", counted)
    with _fleet([]) as (first, _), _fleet([]) as (second, _):
        monkeypatch.setattr(cli, "open_sync_bus", lambda *_: second)
        code = cli.run(
            lane_stores=HandlerDrainLaneStores(),
            argv=["status", "--host", HOST],
            overlay=overlay,
            environ={overlay.emission.home_env: str(tmp_path)},
            sync_bus=first,
        )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["lanes_running"] == 0
    assert len(listens) == 2


def test_a_hold_by_the_guard_of_a_further_lane_serve_is_read() -> None:
    own = LoopbackBus([HOST], clock=clock, lanes={HOST: []})
    other = LoopbackBus([HOST], clock=clock, lanes={HOST: []}, held={HOST: "heat"})
    assert EveryLaneSource((own, other)).held_reason(HOST) == "heat"


def test_a_lane_whose_serve_advertised_nothing_leaves_the_count_unreadable() -> None:
    own = LoopbackBus([HOST], clock=clock, lanes={HOST: []})
    silent = LoopbackBus(
        [HOST], clock=clock, lanes={HOST: []}, silent=frozenset({HOST})
    )
    with pytest.raises(ValueError, match="advertised nothing"):
        EveryLaneSource((own, silent)).running(HOST)


def test_the_console_script_runs_a_verb_as_the_installed_script_calls_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``onex-host-drain`` calls its entry point with no argument."""
    pyproject = Path(__file__).resolve().parents[4] / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["scripts"]
    entry = EntryPoint("onex-host-drain", scripts["onex-host-drain"], "console_scripts")
    monkeypatch.setattr(cli, "load_overlay", lambda _: load_example_overlay())
    monkeypatch.setattr(sys, "argv", ["onex-host-drain", "draining"])
    assert entry.load()() == 0
    assert capsys.readouterr().err == ""
