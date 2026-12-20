# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Place a unit using the host table and current capacity advertisements."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from typing import Literal

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    GH_LOGIN_TOOL,
    clone_writable_from_tools,
    cpu_temp_from_tools,
    disk_watermark_paged,
    draining_until_from_tools,
    run_root_writable_from_tools,
)

from ..models import (
    LAB_WORK_WEIGHT_ENV,
    EnumPlacementDecision,
    EnumRefusalReason,
    ModelHostVerdict,
    ModelLabPlacementRequest,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from .handler_lab_placement import (
    HandlerLabPlacement,
    HostTableError,
    load_host_table,
    repo_name,
)


def newest_per_host(
    advertisements: Iterable[ModelHostCapacityAdvertisement],
) -> list[ModelHostCapacityAdvertisement]:
    """The newest advertisement of each host, ordered by host name."""
    newest: dict[str, ModelHostCapacityAdvertisement] = {}
    for ad in advertisements:
        held = newest.get(ad.host_name)
        if held is None or ad.advertised_at > held.advertised_at:
            newest[ad.host_name] = ad
    return [newest[name] for name in sorted(newest)]


class HandlerLabPoolPlace:
    """COMPUTE handler: table admission followed by capacity admission and ranking.

    The hosts the drain verb stopped (OMN-22905, OMN-24489) are read from the advertisements this placement already holds:
    a host advertises its drain mark as the ``draining-until:`` pseudo-tool, so no second reader and no machine-local state
    stands behind the answer. A mark past its expiry reads as not draining. ``draining_hosts`` on the request adds hosts the
    caller knows of.
    """

    def __init__(
        self,
        *,
        table_source: Callable[[], ModelLabHostsTable] = load_host_table,
        judge: HandlerLabPlacement | None = None,
        environ: Mapping[str, str] | None = None,
        down_hosts: Callable[[], tuple[str, ...]] | None = None,
    ) -> None:
        self._table_source = table_source
        self._judge = judge
        self._environ = environ
        self._down_hosts = down_hosts or self._down_node_hosts

    def _down_node_hosts(self) -> tuple[str, ...]:
        from omnimarket.nodes.node_host_down_reading_effect.runtime_host_down import (
            read_down_hosts,
        )

        return read_down_hosts(self._environ)

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["COMPUTE"]:
        return "COMPUTE"

    def handle(self, request: ModelLabPoolPlaceRequest) -> ModelPlacement:
        if GH_LOGIN_TOOL in request.need_tools:
            # OMN-27153: all GitHub work goes over the bus through the GitHub effect nodes, so a
            # unit that needs a GitHub CLI login is a defect in the unit, never a host to find.
            return ModelPlacement(
                decision=EnumPlacementDecision.REFUSED,
                refusal=EnumRefusalReason.GH_LOGIN_DEFECT,
                verdicts=[],
                detail=(
                    f"the unit declares the {GH_LOGIN_TOOL} need: GitHub work goes over the "
                    "event bus, not through a GitHub CLI login on a host; use "
                    "node_github_repo_gateway_effect (reads), node_github_repo_write_effect "
                    "(writes), node_github_diff_effect (diffs) or "
                    "node_github_job_log_probe_effect (job logs) and drop the need"
                ),
            )
        draining = frozenset(request.draining_hosts)
        down_detail = ""
        try:
            down = frozenset(request.down_hosts) | frozenset(self._down_hosts())
        except (OSError, ValueError, NodeOverlayError) as exc:
            down = frozenset()
            down_detail = (
                f"down reading could not be read ({type(exc).__name__}: {exc}): "
                "placement went on without it"
            )
        replaced_from = ""
        only_host = request.only_host
        if only_host is not None and only_host in down:
            replaced_from = only_host
            only_host = None
        try:
            document = request.table or self._table_source()
            environ = os.environ if self._environ is None else self._environ
            weight = request.weight or environ.get(LAB_WORK_WEIGHT_ENV)
            judge = self._judge or HandlerLabPlacement()
            judged = judge.handle(
                ModelLabPlacementRequest(
                    repo=request.repo,
                    kind=request.kind,
                    weight=weight,
                    host_names=tuple(
                        sorted({ad.host_name for ad in request.advertisements})
                    ),
                    table=document.hosts,
                    unit_needs=document.unit_needs,
                    need_tools=request.need_tools,
                )
            )
        except HostTableError as exc:
            return ModelPlacement(
                decision=EnumPlacementDecision.REFUSED,
                refusal=EnumRefusalReason.COULD_NOT_CHECK,
                verdicts=[],
                detail=str(exc),
            )
        table_verdicts = judged.by_host()
        # OMN-20266: a repo's declared toolchain (node and pnpm for the node repos) is a need of every unit in it, so such a line
        # places only on a host whose advertisement carries each tool and is otherwise refused by name.
        repo_tools = (
            document.repo_tools.get(repo_name(request.repo), ()) if request.repo else ()
        )
        need = frozenset(request.need_tools) | frozenset(repo_tools)
        verdicts: list[ModelHostVerdict] = []
        eligible: list[ModelHostCapacityAdvertisement] = []
        fresh_seen = False
        tools_refused = False
        capacity_refused = False
        gate_causes: dict[str, EnumRefusalReason] = {}
        fresh_hosts: set[str] = set()
        for ad in newest_per_host(request.advertisements):
            age = (request.evaluated_at - ad.advertised_at).total_seconds()
            bound = timedelta(seconds=2 * ad.cadence_seconds).total_seconds()
            table = table_verdicts.get(ad.host_name)
            reason = ""
            if ad.host_name in down:
                reason = "down: the host-down reading reads this host down, so it takes no lane"
            elif age > bound or age < -bound:
                reason = f"stale ({age:.0f}s old, bound {bound:.0f}s)"
            elif only_host is not None and ad.host_name != only_host:
                reason = "not the requested host"
            else:
                fresh_seen = True
                fresh_hosts.add(ad.host_name)
                until = draining_until_from_tools(ad.tools)
                if ad.host_name in draining or (
                    until is not None and request.evaluated_at < until
                ):
                    reason = (
                        "draining: the drain verb stopped placement on this host"
                        + (
                            ""
                            if until is None
                            else f" until {until.strftime('%Y-%m-%dT%H:%M:%SZ')}"
                        )
                    )
                elif disk_watermark_paged(ad.tools) and not (
                    request.read_only and only_host == ad.host_name
                ):
                    reason = (
                        "disk watermark: a volume is past its page mark, so this "
                        "host takes no new unit before the admission floor"
                    )
                elif run_root_writable_from_tools(ad.tools) is False:
                    reason = (
                        "run root: this host's lab-run runs directory is read-only, "
                        "so every unit's prepare step would fail there"
                    )
                elif (
                    request.repo
                    and clone_writable_from_tools(ad.tools, repo_name(request.repo))
                    is False
                ):
                    reason = (
                        f"clone: this host holds no writable clone of "
                        f"{repo_name(request.repo)}, so a unit of that repo would "
                        "fail in prepare or run stale code"
                    )
                elif table is None or not table.eligible:
                    reason = "host table: " + (
                        table.reason
                        if table
                        else "the host table did not judge this host"
                    )
                elif not need <= set(ad.tools):
                    tools_refused = True
                    missing = sorted(need - set(ad.tools))
                    reason = f"missing tools {missing}" + (
                        f" ({repo_name(request.repo)} needs {sorted(repo_tools)}: the lab hosts table repo_tools)"
                        if set(missing) & set(repo_tools)
                        else ""
                    )
                else:
                    bar = (
                        int(table.min_free_gb * 1024**3)
                        if table.min_free_gb is not None
                        else request.min_free_bytes
                    )
                    capacity_refused = True
                    temp = cpu_temp_from_tools(ad.tools)
                    if (
                        temp is not None
                        and table.max_cpu_c is not None
                        and temp > table.max_cpu_c
                    ):
                        reason = (
                            f"hot: CPU {temp:.1f} C is over this host's "
                            f"{table.max_cpu_c:.1f} C hold bar (host table max_cpu_c)"
                        )
                    elif ad.load_per_core > request.max_load_per_core:
                        reason = (
                            f"over the {request.max_load_per_core:.2f} load/core bar"
                        )
                    elif ad.mem_available_bytes < bar:
                        reason = "short of free memory" + (
                            f" (this host's own bar is {bar / 1024**3:.1f}GB)"
                            if table.min_free_gb is not None
                            else ""
                        )
                    elif ad.running_units >= ad.max_units:
                        reason = f"all {ad.max_units} unit slots busy"
            if reason.startswith("disk watermark:"):
                gate_causes[ad.host_name] = EnumRefusalReason.DISK_WATERMARK
            elif reason.startswith("run root:"):
                gate_causes[ad.host_name] = EnumRefusalReason.RUN_ROOT
            elif reason.startswith("clone:"):
                gate_causes[ad.host_name] = EnumRefusalReason.CLONE
            if not reason:
                eligible.append(ad)
            verdicts.append(
                ModelHostVerdict(
                    host_name=ad.host_name,
                    eligible=not reason,
                    reason=reason or "eligible",
                    load_per_core=round(ad.load_per_core, 3),
                    mem_available_gb=round(ad.mem_available_bytes / 1024**3, 1),
                    age_seconds=round(age, 1),
                )
            )
        for host in sorted(down - {ad.host_name for ad in request.advertisements}):
            verdicts.append(
                ModelHostVerdict(
                    host_name=host,
                    eligible=False,
                    reason=(
                        "down: the host-down reading reads this host down, so it takes no lane"
                    ),
                    load_per_core=0.0,
                    mem_available_gb=0.0,
                    age_seconds=0.0,
                )
            )
        detail = down_detail
        if eligible:
            best = min(
                eligible,
                key=lambda ad: (
                    ad.load_per_core / table_verdicts[ad.host_name].speed
                    + ad.rank_penalty,
                    -ad.mem_available_bytes,
                    ad.host_name,
                ),
            )
            return ModelPlacement(
                decision=EnumPlacementDecision.PLACED,
                host_name=best.host_name,
                verdicts=verdicts,
                detail=detail,
                replaced_from=replaced_from,
            )
        if fresh_hosts and fresh_hosts == set(gate_causes):
            # OMN-27764: every fresh host is refused for disk, run root or clone: name that cause and each host's reason.
            causes = set(gate_causes.values())
            gate_refusal = next(
                c
                for c in (
                    EnumRefusalReason.DISK_WATERMARK,
                    EnumRefusalReason.RUN_ROOT,
                    EnumRefusalReason.CLONE,
                )
                if c in causes
            )
            per_host = "; ".join(
                f"{v.host_name}: {v.reason}"
                for v in verdicts
                if v.host_name in gate_causes
            )
            return ModelPlacement(
                decision=EnumPlacementDecision.REFUSED,
                refusal=gate_refusal,
                verdicts=verdicts,
                detail="; ".join(p for p in (detail, per_host) if p),
                replaced_from=replaced_from,
            )
        if not fresh_seen:
            refusal = EnumRefusalReason.COULD_NOT_CHECK
        elif capacity_refused:
            refusal = EnumRefusalReason.OVER_CAPACITY
        elif tools_refused:
            refusal = EnumRefusalReason.MISSING_TOOLS
        else:
            refusal = EnumRefusalReason.HOST_TABLE
        return ModelPlacement(
            decision=EnumPlacementDecision.REFUSED,
            refusal=refusal,
            verdicts=verdicts,
            detail=detail,
            replaced_from=replaced_from,
        )


__all__ = ["HandlerLabPoolPlace", "newest_per_host"]
