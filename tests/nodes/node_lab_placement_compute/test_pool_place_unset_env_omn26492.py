# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host whose probe reads a node's declared name unset takes no unit that runs the node (OMN-26492).

The chain is the one a lab host runs: the probe tick writes its record, the capacity advertisement carries the unset
names, and the pool placement refuses that host for a unit whose need names the node.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_host_installer_overlay_env_probe import (
    runtime_overlay_env_probe_tick as tick,
)
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
    HandlerHostCapacityAdvertiseEffect,
    _probe_record,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    HostReading,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 5, 6, 0, 0, tzinfo=UTC)
GIB = 1024**3
NODE = "node_fixture_readiness"
NAME = "ONEX_DEV_READINESS_HOST"
ALARM = f"ALARM overlay_env_unset host pool-a lacks {NAME}, which node {NODE} declares"


class _Reader:
    def __init__(self, load1: float) -> None:
        self._load1 = load1

    def read(self, tools: list[str]) -> HostReading:
        return HostReading(
            cores=8, load1=self._load1, mem_available_bytes=40 * GIB, tools=("git",)
        )


@pytest.fixture
def probe_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The record the probe tick writes on ``pool-a``, which lacks the name the fixture node declares."""
    overlay = tmp_path / "roots" / NODE / "overlay.yaml"
    overlay.parent.mkdir(parents=True)
    overlay.write_text(f"readiness_host_env: {NAME}\n", encoding="utf-8")
    monkeypatch.setenv("LAB_WORK_HOST_NAME", "pool-a")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    monkeypatch.delenv(NAME, raising=False)
    state = tmp_path / "state"
    assert tick.main(["--omni-home", str(tmp_path), "--state-dir", str(state)]) == 0
    return state / "last-run.json"


def test_the_advertisement_reads_the_record_the_host_unit_declares() -> None:
    assert _probe_record().as_posix().endswith("omni/overlay-env-probe/last-run.json")


def _advertise(
    host: str, record: Path, *, load1: float
) -> ModelHostCapacityAdvertisement:
    ad = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(load1),
        now=lambda: NOW,
        watermark=lambda _host: (),
        run_root=lambda: record.parent,
        registry_root=lambda: None,
        probe_record=lambda: record,
    ).handle(
        ModelHostCapacityProbeRequest(
            host_name=host,
            tools=[],
            running_units=0,
            max_units=2,
            cadence_seconds=10,
        )
    )
    return ad.model_copy(update={"advertised_at": NOW - timedelta(seconds=1)})


def _place(
    record: Path, need: tuple[str, ...], only_host: str | None = None
) -> ModelPlacement:
    """``pool-a`` is the freer host, so it is chosen unless something refuses it."""
    table = ModelLabHostsTable(
        hosts=tuple(
            ModelLabHostRow(name=name, target=name) for name in ("pool-a", "pool-b")
        )
    )
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(
                _advertise("pool-a", record, load1=0.1),
                _advertise("pool-b", record.parent / "no-record.json", load1=2.0),
            ),
            evaluated_at=NOW,
            table=table,
            need_tools=need,
            only_host=only_host,
        )
    )


def test_the_unset_host_is_not_chosen_for_the_node_and_one_alarm_names_it(
    probe_record: Path,
) -> None:
    placement = _place(probe_record, (NODE,))
    assert placement.host_name == "pool-b"
    assert placement.detail.splitlines() == [ALARM]
    assert ALARM in placement.describe()


def test_the_unset_host_is_still_chosen_for_a_unit_that_runs_no_such_node(
    probe_record: Path,
) -> None:
    placement = _place(probe_record, ("node_fixture_other",))
    assert placement.host_name == "pool-a"
    assert placement.detail == ""


def test_a_requested_unset_host_is_given_up_with_its_one_alarm(
    probe_record: Path,
) -> None:
    placement = _place(probe_record, (NODE,), only_host="pool-a")
    assert placement.host_name == "pool-b"
    assert placement.replaced_from == "pool-a"
    assert placement.detail.splitlines() == [ALARM]


def test_a_unit_no_host_can_run_is_refused_naming_the_unset_name(
    probe_record: Path,
) -> None:
    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="pool-a", target="pool-a"),))
    placement = HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(_advertise("pool-a", probe_record, load1=0.1),),
            evaluated_at=NOW,
            table=table,
            need_tools=(NODE,),
        )
    )
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert NAME in placement.verdicts[0].reason
    assert placement.detail.splitlines() == [ALARM]
