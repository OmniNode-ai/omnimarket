# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repo that needs node and pnpm places only on a host that advertises them (OMN-20266).

Exemplar: tests/nodes/node_lab_work_unit_effect/test_placement_skips_parity_failed_host_clone_omn20266.py (a host
advertisement judged by HandlerLabPoolPlace) and tests/nodes/node_lab_fill_plan_compute/test_lab_fill_routing_order.py
(a fill dispatch plan around one host). Lab lanes for webapp and omnidash ended blocked at their first commit because the
hook preflight needs node and pnpm and no placement or fill step asked for them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.models.lane_toolchain import (
    ModelLaneToolchainTable,
    load_lane_toolchain_table,
)
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_fill_plan_compute.handlers.handler_lab_fill_dispatch_plan import (
    HandlerLabFillDispatchPlan,
)
from omnimarket.nodes.node_lab_fill_plan_compute.models import (
    ModelLabFillCapacityResult,
    ModelLabFillDispatchPlanRequest,
    ModelLabFillHostCapacity,
    ModelLabFillPlanConfig,
)
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    HostReading,
)
from omnimarket.nodes.node_lane_toolchain_provision_effect.handlers.handler_lane_toolchain_provision import (
    HandlerLaneToolchainProvision,
)
from omnimarket.nodes.node_lane_toolchain_provision_effect.models import (
    ModelLaneToolchainProvisionHost,
    ModelLaneToolchainProvisionOverlay,
    ModelLaneToolchainProvisionRequest,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 14, 7, 0, 0, tzinfo=UTC)
GIB = 1024**3


def _ad(host: str, tools: Sequence[str]) -> ModelHostCapacityAdvertisement:
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=8,
        load1=0.5,
        mem_available_bytes=40 * GIB,
        tools=sorted(tools),
        running_units=0,
        max_units=2,
        advertised_at=NOW - timedelta(seconds=1),
        cadence_seconds=10,
    )


def _place(repo: str, *ads: ModelHostCapacityAdvertisement) -> Any:
    table = ModelLabHostsTable(
        hosts=tuple(ModelLabHostRow(name=a.host_name, target=a.host_name) for a in ads),
        repo_tools={"webapp": ("node", "pnpm")},
    )
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            repo=repo, advertisements=ads, evaluated_at=NOW, table=table
        )
    )


def test_table_advertises_node_and_pnpm() -> None:
    assert set(load_lane_toolchain_table().advertised) == {"node", "pnpm"}


def test_table_rejects_an_advertised_undeclared_tool() -> None:
    with pytest.raises(ValueError, match="undeclared"):
        ModelLaneToolchainTable.from_yaml_text(
            "tools: {}\nhosts: {}\nadvertised: [pnpm]\n"
        )


def test_webapp_places_on_the_advertising_host_only() -> None:
    bare = _ad("h-bare", ["git"])
    node_only = _ad("h-node", ["git", "node"])
    full = _ad("h-full", ["git", "node", "pnpm"])
    placed = _place("OmniNode-ai/webapp", bare, node_only, full)
    assert placed.decision is EnumPlacementDecision.PLACED
    assert placed.host_name == "h-full"


def test_webapp_with_no_advertising_host_is_refused_by_name() -> None:
    placed = _place(
        "OmniNode-ai/webapp", _ad("h-bare", ["git"]), _ad("h-node", ["git", "node"])
    )
    assert placed.decision is EnumPlacementDecision.REFUSED
    assert placed.refusal is EnumRefusalReason.MISSING_TOOLS
    reasons = {v.host_name: v.reason for v in placed.verdicts}
    assert "pnpm" in reasons["h-node"]
    assert "webapp" in reasons["h-node"]
    assert "node" in reasons["h-bare"]


def test_a_repo_without_a_toolchain_requirement_is_unchanged() -> None:
    assert (
        _place("OmniNode-ai/omnimarket", _ad("h-bare", ["git"])).decision
        is EnumPlacementDecision.PLACED
    )


def test_the_advertisement_probes_the_declared_repo_tools() -> None:
    probed: list[list[str]] = []

    class _Reader:
        def read(self, tools: list[str]) -> HostReading:
            probed.append(list(tools))
            return HostReading(
                cores=8, load1=0.5, mem_available_bytes=40 * GIB, tools=("pnpm",)
            )

    handler = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(), now=lambda: NOW, watermark=lambda _h: ()
    )
    ad = handler.handle(
        ModelHostCapacityProbeRequest(
            host_name="h", tools=[], running_units=0, max_units=2, cadence_seconds=10
        )
    )
    assert {"node", "pnpm"} <= set(probed[0])
    assert "pnpm" in ad.tools


def _fill(repo: str, host_tools: tuple[str, ...]) -> Any:
    host = ModelLabFillHostCapacity(
        name="pool-a",
        lanes=4,
        idle_lanes=4,
        runner_slots=4,
        cap_bound=False,
        codex=False,
        claude=True,
        running=0,
        load_per_core=0.1,
        reason="",
        tools=host_tools,
    )
    return HandlerLabFillDispatchPlan().handle(
        ModelLabFillDispatchPlanRequest(
            candidates=(
                {
                    "kind": "ticket",
                    "ticket": "OMN-10",
                    "repo": repo,
                    "title": "change",
                    "under_parent": True,
                },
            ),
            capacity=ModelLabFillCapacityResult(hosts=(host,), free=4, budget=4),
            config=ModelLabFillPlanConfig(
                parent_ticket="OMN-1", milestone="m", run_key="2026-12-14", max_lanes=4
            ),
            repo_tools={"webapp": ("node", "pnpm")},
        )
    )


def test_fill_defers_an_webapp_line_when_no_host_advertises_the_toolchain() -> None:
    result = _fill("webapp", ("git", "node"))
    assert not result.dispatch
    assert [d.reason for d in result.deferred] == ["no-host-with-tools:node,pnpm"]


def test_fill_places_an_webapp_line_on_an_advertising_host() -> None:
    result = _fill("webapp", ("git", "node", "pnpm"))
    assert [d.host for d in result.dispatch] == ["pool-a"]


def test_fill_leaves_a_repo_without_a_requirement_alone() -> None:
    assert len(_fill("omnimarket", ()).dispatch) == 1


class _Host:
    """A host with node and corepack, and no pnpm until corepack prepares it."""

    def __init__(self) -> None:
        self.ran: list[tuple[str, ...]] = []
        self.pnpm = False

    def exists(self, path: str) -> bool:
        return True

    def link_target(self, path: str) -> str | None:
        return None

    def replace_link(self, path: str, target: str) -> None:
        raise AssertionError("no link expected")

    def file_count(self, path: str) -> int | None:
        return None

    def remove_empty_tree(self, path: str) -> None:
        raise AssertionError("no tree expected")

    def run(self, argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
        self.ran.append(tuple(argv))
        if argv[0] == "node":
            return 0, "v22"
        if argv[:2] == ("corepack", "prepare"):
            self.pnpm = True
        return (
            (0, "11.5.3")
            if argv[0] == "pnpm" and self.pnpm
            else ((127, "pnpm: command not found") if argv[0] == "pnpm" else (0, ""))
        )


def test_pnpm_is_installed_through_corepack_pinned_to_the_declared_version() -> None:
    table = ModelLaneToolchainTable.from_yaml_text(
        """
tools:
  node: {probe: [node, --version], repair: {kind: install}, owner_fix: install node}
  pnpm:
    probe: [pnpm, --version]
    repair: {kind: corepack, pin: "pnpm@11.5.3"}
    owner_fix: corepack ships with node
hosts: {h.test: [node, pnpm]}
"""
    )
    overlay = ModelLaneToolchainProvisionOverlay(
        hosts=(
            ModelLaneToolchainProvisionHost(
                name="h.test",
                home="/h",
                lane_path="/h/bin:/usr/bin",
                lane_bin_dir="/h/bin",
                registry_root="/h/reg",
            ),
        )
    )
    host = _Host()
    result = HandlerLaneToolchainProvision(
        overlay=overlay, table=table, port=host
    ).handle(ModelLaneToolchainProvisionRequest(host="h.test"))
    states = {s.step: s.state for s in result.steps}
    assert states["tool:pnpm"] == "changed", result.steps
    assert ("corepack", "enable", "--install-directory", "/h/bin", "pnpm") in host.ran
    assert ("corepack", "prepare", "pnpm@11.5.3", "--activate") in host.ran
    assert result.operator_steps == ()
