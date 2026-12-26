# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's ``runtime`` block and the deployment overlay the runtime entry reads."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_factory_floor_input import (
    ModelFloorMachineDecl,
    ModelFloorProcessDecl,
)
from omnimarket.models.model_lane_container_budget import (
    ModelLaneContainerBudgetDeclaration,
)


class ModelFactoryFloorSources(BaseModel):
    """Where each source is, relative to the registry home."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    watcher_relpath: str = Field(min_length=1)
    plans_today_dir: str = Field(min_length=1)
    plans_today_file: str = Field(min_length=1)
    linear_snapshot_glob: str = Field(min_length=1)
    placement_relpath: str = Field(min_length=1)
    friction_report_relpath: str = Field(min_length=1)
    linear_titles_glob: str = Field(min_length=1)
    runner_fleet_relpath: str = Field(min_length=1)
    # The host-drift fleet projection node_host_drift_fleet folds (OMN-21867); the Machines tab reads each host's heartbeat from it.
    host_drift_relpath: str = Field(min_length=1)
    # The required contexts the queue-status tick saved: a map keyed by repository (or ``repository:branch``).
    required_contexts_relpath: str = Field(min_length=1)
    # The record node_factory_floor_unresolved_effect writes: the ledger rows older than the window that nothing resolved (OMN-19998).
    unresolved_rows_relpath: str = Field(min_length=1)


class ModelFactoryFloorSourceBars(BaseModel):
    """Minutes after which a source reads ``stale``. One key per source the line board depends on; each is required."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plans: int = Field(gt=0)
    watcher: int = Field(gt=0)
    ledger: int = Field(gt=0)
    plans_today: int = Field(gt=0)
    linear: int = Field(gt=0)
    running_evidence: int = Field(gt=0)
    required_contexts: int = Field(gt=0)
    goal: int = Field(gt=0)
    placement: int = Field(gt=0)


class ModelFactoryFloorLaneSources(BaseModel):
    """Where the live-lane and machine-bay sources are (OMN-21733).

    ``*_env`` names an environment variable that, when set, gives the directory or file; else the ``*_fallback`` is
    taken relative to the user's home (``host_table_relpath`` relative to the registry home).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    remote_lane_dir_env: str = Field(min_length=1)
    remote_lane_dir_fallback: str = Field(min_length=1)
    pool_receipt: str = Field(min_length=1)
    receipt_glob: str = Field(min_length=1)
    receipt_window_hours: int = Field(gt=0)
    # How many lane directories are examined at once: the scan is one metadata read per directory and the directory
    # holds tens of thousands, so one at a time is minutes under the Background clamp the module tick runs in.
    receipt_scan_workers: int = Field(gt=0)
    result_chars: int = Field(gt=0)
    placement_dir_env: str = Field(min_length=1)
    placement_dir_fallback: str = Field(min_length=1)
    lane_marker_min_id: int = Field(gt=0)
    controller_dir_env: str = Field(min_length=1)
    controller_dir_fallback: str = Field(min_length=1)
    process_start_grace_seconds: int = Field(ge=0)


class ModelFactoryFloorCloudSource(BaseModel):
    """The existing cloud node's read operation, called through the canonical runtime."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    node_name: str = Field(min_length=1)
    action: str = Field(min_length=1)
    timeout_seconds: int = Field(gt=0)


class ModelFactoryFloorLimitSources(BaseModel):
    """Limits status mirrors, relative to the registry home (OMN-22010)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    api_meter_relpath: str = Field(min_length=1)
    engines_relpath: str = Field(min_length=1)
    token_pool_glob: str = Field(min_length=1)


class ModelFactoryFloorContainerSource(BaseModel):
    """How a host's container listing is read: ssh to the overlay's target, then the listing command (one JSON object per line)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ssh_options: tuple[str, ...] = Field(min_length=1)
    # `docker ps` with an explicit field list: the default `{{json .}}` makes the daemon compute every container's size.
    listing_command: str = Field(min_length=1)
    timeout_seconds: int = Field(gt=0)


class ModelFactoryFloorOutput(BaseModel):
    """The path the JSON is written to, relative to the registry home."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    relpath: str = Field(min_length=1)


class ModelLedgerArchiveWindow(BaseModel):
    """Where the file ledger's split archives are and how they are named: the window read caches each archive once (OMN-19998).

    The names are the deployment's, in its overlay: the variable holding the live ledger's path, the variable that says the ledger
    record is the file, the archive directory beside the live file, the archive file pattern and the date inside an archive's name.
    ``read_workers`` and ``cache_ttl_seconds`` tune the window read's cache misses: how many archives are read at once and how long
    a cached archive's rows are kept.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_path_env: str = Field(min_length=1)
    ledger_record_env: str = Field(min_length=1)
    archive_subdir: str = Field(min_length=1)
    archive_glob: str = Field(min_length=1)
    archive_date_pattern: str = Field(min_length=1)
    # How many archives the window read may read at once; absent: one at a time, as before.
    read_workers: int | None = Field(default=None, ge=1)
    # How long a cached archive's rows are kept; absent: the source read cache's own backstop.
    cache_ttl_seconds: int | None = Field(default=None, ge=1)


class ModelLedgerProjectionWindow(BaseModel):
    """The window read answered from the work ledger projection instead of the ledger file (OMN-19998, ledger cutover Wave 0).

    ``reader`` is the name this step reads under: the work ledger reader node answers a rows window for a reader its own overlay
    moves (``moved_readers``), and a reader it does not move answers ``not-moved``, which this step refuses and never reads the
    file in its place. With this block present the step opens no ledger file and no archive file. ``cache_ttl_seconds`` has no
    default: the deployment says how long a closed day's rows are kept.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    reader: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    # The window is read one UTC day at a time. A closed day's rows are kept in the source read cache for ``cache_ttl_seconds`` and read
    # again only when it ends; today's rows are read every run. A whole 14-day window in one read measured 102 s for 96 hours on the dev
    # bus (2026-11-14), far past the step's limit. ``read_workers`` is how many closed days are read at once; absent: one at a time.
    cache_ttl_seconds: int = Field(ge=1)
    read_workers: int | None = Field(default=None, ge=1)
    # Seconds after midnight UTC until yesterday's rows are kept: the projection lags the ledger, so a day just ended may lack its last rows.
    settle_seconds: int = Field(ge=0)


class ModelFactoryFloorHeadingSections(BaseModel):
    """Which ``## `` sections of a plan hold its tasks, and how a task heading inside one is written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_section_pattern: str = Field(min_length=1)
    excluded_section_pattern: str = Field(min_length=1)
    task_heading_pattern: str = Field(min_length=1)


class ModelFactoryFloorRuntime(BaseModel):
    """The ``runtime`` block of contract.yaml."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    home_env: str = Field(min_length=1)
    plans_kb_env: str = Field(min_length=1)
    overlay_file_env: str = Field(min_length=1)
    # The landing goal's scope overlay (the one the simple floor reads): the stopped-lane list needs it, and lists none unread.
    goal_scope_overlay_id: str = Field(min_length=1)
    goal_scope_file_env: str = Field(min_length=1)
    goal_ticket_rule_overlay_id: str = Field(min_length=1)
    goal_ticket_rule_file_env: str = Field(min_length=1)
    plugin_root_env: str = Field(min_length=1)
    phoenix_url_env: str = Field(min_length=1)
    ledger_window_days: int = Field(gt=0)
    ledger_cut_chars: int = Field(gt=0)
    ledger_timeout_seconds: int = Field(gt=0)
    running_snapshot_seconds: int = Field(gt=0, strict=True)
    # What the window read uses for the archive block's two tuning values when the deployment overlay names none: how many split archives
    # it reads at once, and how long a cached archive's rows are kept.
    ledger_archive_read_workers: int = Field(ge=1)
    ledger_archive_cache_ttl_seconds: int = Field(ge=1)
    # The row kinds the effect keeps from the window.
    ledger_kinds: tuple[str, ...] = Field(min_length=1)
    # Hours after which the unresolved step's record reads unread (its own margin past the window's edge is the other bound).
    unresolved_max_age_hours: int = Field(gt=0)
    source_max_age_min: ModelFactoryFloorSourceBars
    # The plans repository file with the goal's rows, and the verdicts that close a row.
    goal_relpath: str = Field(min_length=1)
    goal_closed_verdicts: tuple[str, ...] = Field(min_length=1)
    watcher_max_age_min: int = Field(gt=0)
    manifest_suffix: str = Field(min_length=1)
    plan_header_keys: tuple[str, ...] = Field(min_length=1)
    plans_relpath: str = Field(min_length=1)
    heading_task_patterns: tuple[str, ...] = Field(min_length=1)
    heading_sections: ModelFactoryFloorHeadingSections
    sources: ModelFactoryFloorSources
    lane_sources: ModelFactoryFloorLaneSources
    cloud_source: ModelFactoryFloorCloudSource
    limit_sources: ModelFactoryFloorLimitSources
    container_source: ModelFactoryFloorContainerSource
    output: ModelFactoryFloorOutput


class ModelFactoryFloorEffectContract(BaseModel):
    """The ``runtime`` block is the only part of this contract the handler reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    runtime: ModelFactoryFloorRuntime


class ModelFactoryFloorPlanRef(BaseModel):
    """A plan that is not on the plans repository's default branch yet: read from this ref until it is."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)
    ref: str = Field(min_length=1)


class ModelFactoryFloorTaskLinks(BaseModel):
    """The tickets that carry a plan's tasks, for a plan whose own text names none (a task id maps to its tickets)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_path_contains: str = Field(min_length=1)
    tasks: dict[str, tuple[str, ...]] = Field(min_length=1)


class ModelFactoryFloorContainerHost(BaseModel):
    """A machine whose lane containers are read: the name the budget declarations use and the ssh target that reaches it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    ssh_target: str = Field(min_length=1)


class ModelFactoryFloorLedgerProjection(BaseModel):
    """The window read from the work ledger projection instead of the ledger file (OMN-24490), one UTC day at a time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reader: str = Field(min_length=1)
    cache_ttl_seconds: int = Field(gt=0)
    read_workers: int = Field(default=1, gt=0)
    settle_seconds: int = Field(default=0, ge=0)


class ModelFactoryFloorOverlay(BaseModel):
    """Deployment choice: which plans are lines and which machines are bays. There is no packaged default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_path_contains: tuple[str, ...] = Field(min_length=1)
    # Optional argv prefix ending in `onex node`, e.g. ssh to the reachable state owner.
    # Empty calls the node on the publisher. Paths are resolved by the node on its own host.
    cloud_accounts_node_command: tuple[str, ...] = ()
    # The machines drawn as bays, in order. A machine not listed here is never drawn, whatever the pool read holds.
    machines: tuple[ModelFloorMachineDecl, ...] = ()
    # The shared lab host table (caps, repair), relative to the registry home, for a deployment where the host_table_env
    # variable is not set. Empty: the host table is unread unless the variable names it.
    host_table_relpath: str = ""
    # Plans on a branch that has not merged: a line drawn from the ref until the plan reaches the default branch.
    plan_refs: tuple[ModelFactoryFloorPlanRef, ...] = ()
    # Which tickets carry which task of a plan whose text names none.
    plan_task_links: tuple[ModelFactoryFloorTaskLinks, ...] = ()
    # The declared line (a plan_path_contains text) that shows each lane's application containers; empty shows none.
    container_read_line: str = ""
    container_hosts: tuple[ModelFactoryFloorContainerHost, ...] = ()
    container_budgets: tuple[ModelLaneContainerBudgetDeclaration, ...] = ()
    # The ledger reader's row source for the window read (its ``--source``: file, db or compare; the reader refuses another).
    # None names no source and leaves the reader its own default, which on a host whose ledger record is the bus is the bus read.
    ledger_source: str | None = Field(default=None, min_length=1)
    # Where the file ledger's split archives are, so the window read keeps each archive's rows in the source read cache and reads only
    # the live ledger each cycle (OMN-19998). Absent: the window is read as before.
    ledger_archives: ModelLedgerArchiveWindow | None = None
    # Present: the window read is a rows read of the work ledger projection under this reader name, and no ledger file is read.
    # Absent: the file read above (ledger_source, ledger_archives) as before.
    ledger_projection: ModelLedgerProjectionWindow | None = None
    # The line board's declarations (OMN-22368). No default: an overlay without them is refused by name.
    processes: tuple[ModelFloorProcessDecl, ...]
    roles: tuple[str, ...]
    release_required_repos: tuple[str, ...]
    held_gates: tuple[str, ...]
