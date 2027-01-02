# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host with too many processes in disk wait takes no new unit (OMN-28167).

Linux CPU and I/O pressure can stay under their bars while hundreds of processes sit in uninterruptible wait,
so the count is a limit of its own. The limit lives only in the settings store; without it nothing changes.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.host_capacity_overlay import load_host_capacity_limits
from omnimarket.models.model_admit_bars import ModelAdmitBarsDocument
from omnimarket.models.model_host_capacity import ModelHostCapacityBars
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    HostReading,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers import (
    load_settable_settings,
)
from tests.helpers.admit_limits import ADMIT_LIMITS, AdmitStore

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("host_capacity_overlay")]


class _Reader:
    def read(self, _tools: list[str]) -> HostReading:
        return HostReading(
            cores=80,
            load1=1000.0,
            mem_available_bytes=200 * 1024**3,
            mem_total_bytes=376 * 1024**3,
            tools=(),
            swap_in_kb_s=0.0,
            swap_out_kb_s=0.0,
            cpu_psi_avg60=29.0,
            io_psi_avg60=15.0,
        )


def _refusal(waiting: int | None, limit: int | None) -> str:
    def limits() -> ModelHostCapacityBars:
        bars = load_host_capacity_limits()
        return bars.model_copy(update={"max_disk_wait_procs": limit})

    advertise = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(),
        limits=limits,
        disk_wait=lambda: waiting,
        watermark=lambda _host: (),
    )
    return advertise.handle(
        ModelHostCapacityProbeRequest(host_name="h1", max_units=10, cadence_seconds=10)
    ).capacity_refusal


def test_more_processes_in_disk_wait_than_the_limit_refuses_the_host() -> None:
    refusal = _refusal(waiting=238, limit=20)
    assert "238 processes in disk wait" in refusal
    assert "20" in refusal


def test_at_the_limit_unread_or_with_no_stored_limit_the_host_is_judged_as_before() -> (
    None
):
    assert _refusal(waiting=20, limit=20) == ""
    assert _refusal(waiting=None, limit=20) == ""
    assert _refusal(waiting=900, limit=None) == ""


def test_the_limit_is_a_setting_and_is_optional_in_the_stored_document() -> None:
    held = ModelAdmitBarsDocument.model_validate(
        {"admit": {**ADMIT_LIMITS, "max_disk_wait_procs": 20}}
    )
    assert held.admit.max_disk_wait_procs == 20
    assert (
        ModelAdmitBarsDocument.model_validate(
            {"admit": ADMIT_LIMITS}
        ).admit.max_disk_wait_procs
        is None
    )


def test_the_reading_counts_processes_in_uninterruptible_wait(tmp_path: Path) -> None:
    for pid, state in (("1", "S"), ("2", "D"), ("3", "D"), ("4", "R")):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "stat").write_text(f"{pid} (a) b) {state} 1 1\n")
    (tmp_path / "5").mkdir()  # a process that ended while it was read
    (tmp_path / "self").mkdir()
    assert HandlerHostCapacityAdvertiseEffect.disk_wait_procs(tmp_path) == 2
    assert (
        HandlerHostCapacityAdvertiseEffect.disk_wait_procs(tmp_path / "absent") is None
    )


def _declare_store_with_limit(monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    """A declared settings store holding ``limit``; the real loader reads it."""
    store = AdmitStore({"admit": {**ADMIT_LIMITS, "max_disk_wait_procs": limit}})
    monkeypatch.setattr(
        "omnimarket.handlers.admit_bars_overlay.resolve_declared_overlay_store",
        lambda _env: store,
    )


def test_a_stored_limit_reaches_the_loaded_host_capacity_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare_store_with_limit(monkeypatch, 20)
    assert load_host_capacity_limits().max_disk_wait_procs == 20


def test_the_handler_as_built_reads_the_count_and_the_stored_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare_store_with_limit(monkeypatch, 20)
    monkeypatch.setattr(
        HandlerHostCapacityAdvertiseEffect,
        "disk_wait_procs",
        staticmethod(lambda: 238),
    )
    advertise = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(),
        watermark=lambda _host: (),
    )
    refusal = advertise.handle(
        ModelHostCapacityProbeRequest(host_name="h1", max_units=10, cadence_seconds=10)
    ).capacity_refusal
    assert "238 processes in disk wait > 20" in refusal


def test_the_limit_is_declared_settable() -> None:
    raw = (
        resources.files("omnimarket.nodes.node_overlay_setting_set_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    contract = yaml.safe_load(raw)
    settings = load_settable_settings(contract)
    matching = [
        spec
        for spec in settings
        if spec.overlay_id == "node_host_capability_compute"
        and spec.resolve("admit.max_disk_wait_procs") is not None
    ]
    assert len(matching) == 1
    spec = matching[0]
    assert spec.resolve("admit.max_disk_wait_procs") == "admit/max_disk_wait_procs"
    assert (
        spec.document_model
        == "omnimarket.models.model_admit_bars:ModelAdmitBarsDocument"
    )
