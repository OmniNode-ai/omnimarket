# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Place a unit using the host table and current capacity advertisements."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal

from omnimarket.events.model_ledger_row_event import (
    ModelLedgerHoldEvent,
    ModelLedgerReleaseEvent,
    ModelLedgerRowEventBase,
)
from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.handlers.admit_bars_overlay import load_admit_bars
from omnimarket.handlers.ledger_row_parser import parse_ledger_row
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.declared_source import resolve_lane_overlay_store
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.landing_priority.model_landing_priority import (
    ModelLandingPriority,
)
from omnimarket.models.model_admit_bars import ModelAdmitBars
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_lab_pool_place import TEST_FOLDER_TOOL_PREFIX
from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    GH_LOGIN_TOOL,
    clone_writable_from_tools,
    cpu_temp_from_tools,
    disk_watermark_paged,
    disk_watermark_reason,
    draining_until_from_tools,
    environment_reading_from_tools,
    run_root_writable_from_tools,
)
from omnimarket.nodes.node_lane_guard_unit_effect.runtime_lane_guard_host import (
    DEFAULT_MEM_BYTES,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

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
    command_needs_of,
    load_host_table,
    load_placement_rules,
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


_GIB = 1024**3


def _lease_end(until: str) -> datetime | None:
    """The ``until=`` cell as a time; None for one that states none, which stands until released."""
    try:
        end = datetime.fromisoformat(until)
    except ValueError:
        return None
    return end if end.tzinfo else end.replace(tzinfo=UTC)


def _stamped(rows: Sequence[str]) -> Iterable[tuple[datetime, ModelLedgerRowEventBase]]:
    """Each row the shared parser can type, with its time; a line that is no ledger row is left out."""
    for row in rows:
        try:
            event = parse_ledger_row(row)
            stamp = datetime.fromisoformat(event.row_timestamp)
        except ValueError:
            continue
        yield stamp, event


def leased_hosts(
    rows: Sequence[str], now: datetime, marker: str
) -> dict[str, frozenset[str]]:
    """Host name -> the lanes whose lease on it stands at ``now``.

    A lease is a HOLD row with an ``id=``, a ``surface=`` cell and ``marker`` followed by the host's name, stamped
    no later than ``now``, not named by a RELEASE row's ``re=`` and not past its ``until=``."""
    named = re.compile(re.escape(marker) + r"\s+([\w.-]+)")
    events = [event for stamp, event in _stamped(rows) if stamp <= now]
    released = {
        hold.strip()
        for event in events
        if isinstance(event, ModelLedgerReleaseEvent)
        for hold in (event.re or "").split(",")
    }
    leases: dict[str, set[str]] = {}
    for event in events:
        if not isinstance(event, ModelLedgerHoldEvent):
            continue
        match = named.search(event.free_text)
        end = _lease_end(event.until or "")
        if (
            match
            and event.scope_surface is not None
            and event.hold_id
            and event.hold_id not in released
            and (end is None or end > now)
        ):
            host = match.group(1).rstrip(".")
            leases.setdefault(host, set()).add(event.row_lane or "")
    return {host: frozenset(lanes) for host, lanes in leases.items()}


#: A serve process advertises this beside its page mark when no marked volume holds a folder its units write (OMN-28167);
#: the value names the needs and kinds that stay refused.
_SPARE_TOOL_PREFIX = "disk-watermark-spare:"


def _spares(ad: ModelHostCapacityAdvertisement, wants: frozenset[str]) -> bool:
    """Whether a host past its page mark still takes a unit that wants ``wants`` (its needs and its kind)."""
    return any(
        tool.startswith(_SPARE_TOOL_PREFIX)
        and not wants & set(tool[len(_SPARE_TOOL_PREFIX) :].split(","))
        for tool in ad.tools
    )


def _shared_load_refusal(
    ad: ModelHostCapacityAdvertisement, bars: ModelAdmitBars
) -> str:
    """The shared load rule: a CPU or I/O pressure over its bar refuses; load per core judges only a reading that lacks one of them."""
    over = [
        f"{name} pressure {have:.1f}% > {bar:g}%"
        for name, have, bar in (
            ("CPU", ad.cpu_psi_avg60, bars.max_cpu_psi),
            ("IO", ad.io_psi_avg60, bars.max_io_psi),
        )
        if have is not None and have > bar
    ]
    if over:
        return f"PRESSURE-OVER-BAR: {', '.join(over)}"
    unread = ad.cpu_psi_avg60 is None or ad.io_psi_avg60 is None
    if unread and ad.load_per_core > bars.max_load_per_core:
        return f"over the {bars.max_load_per_core:.2f} load/core bar"
    return ""


def _load_refusal(
    ad: ModelHostCapacityAdvertisement,
    stated_bar: float | None,
    bars: ModelAdmitBars | None,
) -> str:
    """The caller's own load bar when it states one, else the shared rule."""
    if stated_bar is None:
        assert bars is not None
        return _shared_load_refusal(ad, bars)
    if ad.load_per_core > stated_bar:
        return f"over the {stated_bar:.2f} load/core bar"
    return ""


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
        bars_source: Callable[
            [Mapping[str, str] | None], ModelAdmitBars
        ] = load_admit_bars,
        lease_rows: Callable[[], Sequence[str]] | None = None,
    ) -> None:
        self._table_source = table_source
        self._judge = judge
        self._environ = environ
        self._down_hosts = down_hosts or self._down_node_hosts
        self._bars_source = bars_source
        self._lease_rows = lease_rows or self._ledger_lease_rows

    def _down_node_hosts(self) -> tuple[str, ...]:
        from omnimarket.nodes.node_host_down_reading_effect.runtime_host_down import (
            read_down_hosts,
        )

        return read_down_hosts(self._environ)

    def _ledger_lease_rows(self) -> Sequence[str]:
        """The HOLD and RELEASE rows, as far back as the stored setting reads a HOLD."""
        rule = load_placement_rules().lab_lease
        if rule is None:
            return ()
        env = process_environment() if self._environ is None else self._environ
        try:
            lane = resolve_lane_overlay_store(env)
            priority = load_store_setting(
                "landing_priority",
                ModelLandingPriority,
                env,
                store=None if lane is None else lane.store,
            )
        except Exception as exc:  # any settings failure leaves the window unknown
            raise LedgerReadError(
                f"how far back a HOLD is read could not be loaded: {type(exc).__name__}"
            ) from exc
        return SubprocessLedgerRowsReader(env).rows(
            reader=rule.reader,
            window_hours=priority.hold_window_hours,
            kinds=("HOLD", "RELEASE"),
        )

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
        bars: ModelAdmitBars | None = None
        if request.max_load_per_core is None or request.min_free_bytes is None:
            try:
                bars = self._bars_source(self._environ)
            except (OSError, ValueError, NodeOverlayError) as exc:
                return ModelPlacement(
                    decision=EnumPlacementDecision.REFUSED,
                    refusal=EnumRefusalReason.ADMISSION_LIMITS_UNREAD,
                    verdicts=[],
                    detail=(
                        "the shared admission limits could not be read "
                        f"({type(exc).__name__}: {exc})"
                    ),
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
            rules = judge.rules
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
        heard_tools = {tool for ad in request.advertisements for tool in ad.tools}
        held_folders = frozenset(
            rule.folder
            for rule in rules.command_needs
            if request.repo
            and f"{TEST_FOLDER_TOOL_PREFIX}{repo_name(request.repo)}:{rule.folder}"
            in heard_tools
        )
        command_needs = command_needs_of(
            request.command,
            rules.command_needs,
            held_folders,
            frozenset(rules.pytest_value_options),
        )
        need |= frozenset(command_needs)
        leases: dict[str, frozenset[str]] = {}
        if rules.lab_lease is not None:
            try:
                leases = leased_hosts(
                    self._lease_rows(), request.evaluated_at, rules.lab_lease.marker
                )
            except LedgerReadError as exc:
                unread = (
                    f"landing leases could not be read ({exc}): "
                    "placement went on without them"
                )
                down_detail = "; ".join(p for p in (down_detail, unread) if p)
        environment_repo = (
            repo_name(request.test_environment_repo)
            if request.test_environment_repo
            else ""
        )
        verdicts: list[ModelHostVerdict] = []
        eligible: list[ModelHostCapacityAdvertisement] = []
        fresh_seen = False
        tools_refused = False
        capacity_refused = False
        gate_causes: dict[str, EnumRefusalReason] = {}
        fresh_hosts: set[str] = set()
        # OMN-21470: the requested host was refused for a drain, a capacity reading or full unit slots.
        requested_overflowed = False
        for ad in newest_per_host(request.advertisements):
            age = (request.evaluated_at - ad.advertised_at).total_seconds()
            bound = timedelta(seconds=2 * ad.cadence_seconds).total_seconds()
            table = table_verdicts.get(ad.host_name)
            reason = ""
            if ad.host_name in request.avoid_hosts:
                # The host did advertise, so a refusal it leaves behind is "no host admits it", not "nothing heard".
                fresh_seen = True
                reason = "left alone by the caller"
            elif ad.host_name in down:
                reason = "down: the host-down reading reads this host down, so it takes no lane"
            elif age > bound or age < -bound:
                reason = f"stale ({age:.0f}s old, bound {bound:.0f}s)"
            elif only_host is not None and ad.host_name != only_host:
                reason = "not the requested host"
            else:
                fresh_seen = True
                fresh_hosts.add(ad.host_name)
                until = draining_until_from_tools(ad.tools)
                # A unit that names no lane holds no lease.
                others = leases.get(ad.host_name, frozenset()) - (
                    {request.lane} if request.lane else set()
                )
                if ad.host_name in draining or (
                    until is not None and request.evaluated_at < until
                ):
                    requested_overflowed = only_host is not None
                    reason = (
                        "draining: the drain verb stopped placement on this host"
                        + (
                            ""
                            if until is None
                            else f" until {until.strftime('%Y-%m-%dT%H:%M:%SZ')}"
                        )
                    )
                elif others:
                    # A lease ends by itself, so it reads as capacity: a caller that waits for a place waits it out.
                    requested_overflowed = only_host is not None
                    capacity_refused = True
                    reason = f"landing lease: held by {', '.join(sorted(others))}"
                elif disk_watermark_paged(ad.tools) and not (
                    (request.read_only and only_host == ad.host_name)
                    or _spares(ad, need | {request.kind})
                ):
                    reason = disk_watermark_reason(ad.tools)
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
                elif (
                    environment_repo
                    and (
                        current := environment_reading_from_tools(
                            ad.tools, environment_repo
                        )
                    )
                    is not True
                ):
                    reason = (
                        f"test environment unknown: this host advertises no reading of "
                        f"{environment_repo}'s test environment"
                        if current is None
                        else f"test environment stale: this host's test environment of "
                        f"{environment_repo} is out of date"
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
                    reason += "".join(
                        f" ({command_needs[tool]})"
                        for tool in missing
                        if tool in command_needs
                    )
                else:
                    if table.min_free_gb is not None:
                        bar = int(table.min_free_gb * _GIB)
                    elif request.min_free_bytes is not None:
                        bar = request.min_free_bytes
                    else:
                        assert bars is not None
                        bar = DEFAULT_MEM_BYTES + int(bars.headroom_gb * _GIB)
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
                    elif ad.capacity_refusal:
                        reason = f"capacity: {ad.capacity_refusal}"
                    elif load_reason := _load_refusal(
                        ad, request.max_load_per_core, bars
                    ):
                        reason = load_reason
                    elif (
                        request.min_free_bytes is None
                        and bars is not None
                        and ad.swap_out_kb_s is not None
                        and ad.swap_out_kb_s > bars.max_swap_out_kb_s
                    ):
                        reason = (
                            f"swap-out {ad.swap_out_kb_s:.0f} KB/s > "
                            f"{bars.max_swap_out_kb_s:.0f} KB/s"
                        )
                    elif ad.mem_available_bytes < bar:
                        reason = "short of free memory" + (
                            f" (this host's own bar is {bar / 1024**3:.1f}GB)"
                            if table.min_free_gb is not None
                            else ""
                        )
                    elif ad.running_units >= ad.max_units:
                        reason = f"all {ad.max_units} unit slots busy"
                    requested_overflowed = only_host is not None and bool(reason)
            if reason.startswith("disk watermark:"):
                gate_causes[ad.host_name] = EnumRefusalReason.DISK_WATERMARK
            elif reason.startswith("run root:"):
                gate_causes[ad.host_name] = EnumRefusalReason.RUN_ROOT
            elif reason.startswith("clone:"):
                gate_causes[ad.host_name] = EnumRefusalReason.CLONE
            elif reason.startswith("test environment stale:"):
                gate_causes[ad.host_name] = EnumRefusalReason.TEST_ENVIRONMENT_STALE
            elif reason.startswith("test environment unknown:"):
                gate_causes[ad.host_name] = EnumRefusalReason.TEST_ENVIRONMENT_UNKNOWN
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
                    cause=gate_causes.get(ad.host_name),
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
        if requested_overflowed and not (request.read_only or request.strict_host):
            # A requested host is a preference: judge every host under the same bars and name the one given up.
            rejudged = self.handle(request.model_copy(update={"only_host": None}))
            return rejudged.model_copy(update={"replaced_from": only_host})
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
            # OMN-27764: every fresh host is refused for disk, run root, clone or test environment: name that cause and each
            # host's reason.
            causes = set(gate_causes.values())
            gate_refusal = next(
                c
                for c in (
                    EnumRefusalReason.DISK_WATERMARK,
                    EnumRefusalReason.RUN_ROOT,
                    EnumRefusalReason.CLONE,
                    EnumRefusalReason.TEST_ENVIRONMENT_STALE,
                    EnumRefusalReason.TEST_ENVIRONMENT_UNKNOWN,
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


__all__ = ["HandlerLabPoolPlace", "leased_hosts", "newest_per_host"]
