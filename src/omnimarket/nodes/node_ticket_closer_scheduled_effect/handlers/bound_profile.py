# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the real adapters into the scheduled ticket closer (OMN-24301)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.handlers.scm.handler_gateway_read_client import (
    DEFAULT_GATEWAY_TIMEOUT_S,
    HandlerGatewayReadClient,
)
from omnimarket.handlers.ticket.gateway_open_prs import (
    GatewayOpenPullRequests,
)
from omnimarket.models.ticket_closer import ModelTicketCloserScheduleOverlay
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
    watcher_state_path,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.closer_protocols import (
    ProtocolCloserCandidateSource,
    ProtocolCloserVerifier,
    ProtocolTicketDoneWriter,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    ContractCandidateSource,
    GitCloneMergeReader,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.dod_verify_reading import (
    DodVerifyReader,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.lab_pass_receipts import (
    build_runtime_receipts,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    bus_ticket_call,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_done_writer import (
    BusTicketDoneWriter,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_reader import (
    BusTicketReader,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.watcher_candidate_source import (
    UnionCandidateSource,
    WatcherMergedCandidateSource,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.watcher_merge_index import (
    WatcherMergeIndex,
)


class BoundProfileRefusedError(Exception):
    """The bound profile is missing a value the real adapters require."""


@dataclass(frozen=True)
class CloserParts:
    """The bound closer checks the same PR scope at discovery and before each write."""

    source: ProtocolCloserCandidateSource
    verifier: ProtocolCloserVerifier
    writer: ProtocolTicketDoneWriter
    open_prs: GatewayOpenPullRequests
    repositories: Mapping[str, str]


def bound_closer_parts(
    schedule: ModelTicketCloserScheduleOverlay,
    environ: Mapping[str, str],
    clock: Callable[[], datetime] | None = None,
) -> CloserParts:
    """Build the real adapters from the schedule overlay, or refuse naming the missing thing."""
    if schedule.home_env is None:
        raise BoundProfileRefusedError("home_env is not set in the schedule overlay")
    home = environ.get(schedule.home_env, "")
    if not home:
        raise BoundProfileRefusedError(
            f"environment variable {schedule.home_env} is unset or empty"
        )
    if schedule.bus_lane is None:
        raise BoundProfileRefusedError("bus_lane is not set in the schedule overlay")
    if schedule.ticket_timeout_seconds is None:
        raise BoundProfileRefusedError(
            "ticket_timeout_seconds is not set in the schedule overlay"
        )
    if schedule.scan_limit is None:
        raise BoundProfileRefusedError("scan_limit is not set in the schedule overlay")
    try:
        scope = load_scope_overlay()
    except Exception as exc:
        raise BoundProfileRefusedError(
            f"scope overlay could not be loaded: {type(exc).__name__}"
        ) from exc
    now_clock = clock if clock is not None else (lambda: datetime.now(UTC))
    root = Path(home)
    repositories = {
        str(clone_path(root, repo)): f"{scope.github_owner}/{repo.name}"
        for repo in scope.pr_repositories
    }
    if len(repositories) != len(scope.pr_repositories):
        raise BoundProfileRefusedError("ambiguous repository for a scope clone")
    if not any((Path(path) / ".git").exists() for path in repositories):
        raise BoundProfileRefusedError(
            f"no clone of any scope repository under {schedule.home_env}"
        )
    call = bus_ticket_call(
        bus_lane=schedule.bus_lane,
        timeout_s=schedule.ticket_timeout_seconds,
        workspace_config_root=schedule.workspace_config_root,
    )
    state_path = watcher_state_path(root, environ)
    merges = GitCloneMergeReader(root, scope)
    tickets = BusTicketReader(call, schedule.lane)
    receipts = build_runtime_receipts(environ)
    open_prs = GatewayOpenPullRequests(
        HandlerGatewayReadClient().read, scope, DEFAULT_GATEWAY_TIMEOUT_S
    )
    contract_source = ContractCandidateSource(
        contracts=WatcherMergeIndex(state_path, scope, now_clock),
        merges=merges,
        tickets=tickets,
        open_prs=open_prs,
        eligible_states=frozenset(scope.eligible_states),
        scan_limit=schedule.scan_limit,
        receipts=receipts,
    )
    # The second source (OMN-25856): merged changes the watcher recorded, whose ticket is not Done or Canceled.
    watcher_source = WatcherMergedCandidateSource(
        state_path=state_path,
        scope=scope,
        clock=now_clock,
        tickets=tickets,
        merges=merges,
        receipts=receipts,
    )
    source = UnionCandidateSource(contract_source, watcher_source)
    verifier = DodVerifyReader()
    writer = BusTicketDoneWriter(call)
    return CloserParts(
        source=source,
        verifier=verifier,
        writer=writer,
        open_prs=open_prs,
        repositories=repositories,
    )
