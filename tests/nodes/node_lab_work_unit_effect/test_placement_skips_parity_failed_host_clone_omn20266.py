# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pool placement skips a host that holds no writable clone of the unit's repository (OMN-20266).

A host without the repository's clone admitted a unit on load alone, and the unit then failed in prepare. The host
capacity advertisement now carries ``clone-writable:<repo>:true|false`` per clone under the registry root plus a
``clone-root:read`` marker, and HandlerLabPoolPlace refuses a host whose advertisement lacks a writable clone of the
request's repo. A host that does not advertise the marker (unread) stays placeable.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    CLONE_ROOT_READ_TOOL,
    HostReading,
    clone_writable_from_tools,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 9, 6, 0, 0, tzinfo=UTC)
GIB = 1024**3


class _Reader:
    def read(self, tools: list[str]) -> HostReading:
        return HostReading(
            cores=8, load1=0.5, mem_available_bytes=40 * GIB, tools=("git",)
        )


def _registry(tmp_path: Path, *clones: str) -> Path:
    root = tmp_path / "registry"
    root.mkdir()
    for name in clones:
        (root / name / ".git").mkdir(parents=True)
    return root


def _advertise(registry: Path) -> ModelHostCapacityAdvertisement:
    handler = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(),
        now=lambda: NOW,
        watermark=lambda _host: (),
        run_root=lambda: registry / "no-runs-dir",
        registry_root=lambda: registry,
    )
    return handler.handle(
        ModelHostCapacityProbeRequest(
            host_name="pool-a",
            tools=[],
            running_units=0,
            max_units=2,
            cadence_seconds=10,
        )
    )


def _place(ad: ModelHostCapacityAdvertisement, repo: str) -> ModelPlacement:
    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="pool-a", target="pool-a"),))
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            repo=repo,
            advertisements=(
                ad.model_copy(update={"advertised_at": NOW - timedelta(seconds=1)}),
            ),
            evaluated_at=NOW,
            table=table,
        )
    )


def test_golden_chain_placement_skips_parity_failed_host_with_the_clone_present(
    tmp_path: Path,
) -> None:
    ad = _advertise(_registry(tmp_path, "omnimarket"))
    assert clone_writable_from_tools(ad.tools, "omnimarket") is True
    assert _place(ad, "OmniNode-ai/omnimarket").decision is EnumPlacementDecision.PLACED


def test_error_chain_placement_skips_parity_failed_host_missing_the_clone(
    tmp_path: Path,
) -> None:
    ad = _advertise(_registry(tmp_path, "omnimarket"))
    assert clone_writable_from_tools(ad.tools, "omniclaude") is False
    placement = _place(ad, "OmniNode-ai/omniclaude")
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert "clone" in placement.verdicts[0].reason
    assert "omniclaude" in placement.verdicts[0].reason


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes through mode 555")
def test_error_chain_placement_skips_parity_failed_host_with_a_read_only_clone(
    tmp_path: Path,
) -> None:
    registry = _registry(tmp_path, "omnimarket")
    (registry / "omnimarket").chmod(0o555)
    try:
        ad = _advertise(registry)
    finally:
        (registry / "omnimarket").chmod(0o755)
    assert clone_writable_from_tools(ad.tools, "omnimarket") is False
    assert _place(ad, "omnimarket").decision is EnumPlacementDecision.REFUSED


def test_a_host_that_reads_no_registry_root_stays_placeable(tmp_path: Path) -> None:
    ad = _advertise(tmp_path / "absent")
    assert CLONE_ROOT_READ_TOOL not in ad.tools
    assert clone_writable_from_tools(ad.tools, "omnimarket") is None
    assert _place(ad, "omnimarket").decision is EnumPlacementDecision.PLACED


def test_a_request_naming_no_repo_is_not_refused_for_a_clone(tmp_path: Path) -> None:
    ad = _advertise(_registry(tmp_path, "omnimarket"))
    assert _place(ad, "").decision is EnumPlacementDecision.PLACED
