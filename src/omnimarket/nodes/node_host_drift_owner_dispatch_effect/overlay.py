# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_host_drift_owner_dispatch_effect: every bound, actor, path and command of the pass (OMN-24239).

Found at ``<root>/node_host_drift_owner_dispatch_effect/overlay.yaml`` under a root named in
``ONEX_SKILL_OVERLAY_ROOTS``. The package ships ``overlay.example.yaml`` (the in-memory backend,
synthetic values). Nothing here has a default: an absent key refuses the load and names it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.model_alarm_owner_responder import (
    ModelAlarmOwnerPolicy,
)
from omnimarket.models.secret_store.model_secret_store_overlay import (
    ModelSecretStoreOverlay,
)

NODE_NAME = "node_host_drift_owner_dispatch_effect"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelAlarmCells(_Frozen):
    """The cells of the FRICTION row an open drift item is rendered as, for the responder to read."""

    lane: str = Field(min_length=1)
    #: The actor the responder's policy reads rows of (the same value as ``policy.alarm_actor``).
    actor: str = Field(min_length=1)
    friction_class: str = Field(min_length=1)
    #: The condition the responder's policy lists in ``policy.conditions``.
    condition: str = Field(min_length=1)
    ticket: str = Field(pattern=r"^OMN-\d+$")
    evidence_limit: int = Field(ge=1)


class ModelLiveLanesSettings(_Frozen):
    """How the lanes already live are read from the rolling ledger, over the bus."""

    #: The ledger query command (argv); the node adds ``--query rows --kind <K> --term <T> --since <S> --limit <N>``.
    query_command: tuple[str, ...] = Field(min_length=1)
    lookback_hours: float = Field(gt=0)
    row_limit: int = Field(ge=1)
    timeout_seconds: float = Field(gt=0)


class ModelLaneFollowUp(_Frozen):
    """What the pass does about the lane the dispatch record names for an open item (OMN-24239)."""

    #: A recorded lane with no CLAIM this many seconds after its dispatch never started.
    claim_bound_seconds: float = Field(gt=0)
    #: The most lanes one cause gets inside one redispatch window.
    max_lanes_per_window: int = Field(ge=1)


class ModelDispatchSettings(_Frozen):
    """The remote-lane runner the pass starts a lane with."""

    interpreter: str = Field(min_length=1)
    #: The environment variable that holds the path of the runner script, set by the unit's declaration.
    runner_env: str = Field(min_length=1)
    #: The environment variable that holds the directory the runner reads its plugin config from (``--claude-dir``), set by the
    #: unit's declaration, and the plugins (``<plugin>@<marketplace>``) the runner ships to the lane (one ``--plugin`` each).
    #: Both are named together or neither is. Transition (OMN-24423): they have no value in the overlays repository's main yet,
    #: and the CI job that loads that main through this model needs them absent to pass; the follow-up that makes them
    #: required lands once the overlay names them.
    claude_dir_env: str = ""
    plugins: tuple[str, ...] = ()
    subcommand: str = Field(min_length=1)
    model: str = Field(min_length=1)
    ticket: str = Field(pattern=r"^OMN-\d+$")
    #: Directory (relative to the working directory) the briefs and runner logs are written to.
    briefs_dir: str = Field(min_length=1)
    #: A runner still running after this many seconds is a lane that started.
    settle_seconds: float = Field(gt=0)
    extra_args: tuple[str, ...]

    @model_validator(mode="after")
    def _claude_dir_and_plugins_come_together(self) -> ModelDispatchSettings:
        if bool(self.claude_dir_env) != bool(self.plugins):
            raise ValueError(
                "dispatch.claude_dir_env and dispatch.plugins are named together or neither is"
            )
        return self


class ModelBriefSections(_Frozen):
    """The lines of the task part of a fix lane's brief that the lane-brief check and the lane read (one value each)."""

    exemplars: str = Field(min_length=1)
    seams: str = Field(min_length=1)
    runtime: str = Field(min_length=1)
    delegation: str = Field(min_length=1)


class ModelBriefSettings(_Frozen):
    """How a fix lane's brief is built and checked: the same lane-brief path the lab fill's briefs take."""

    #: The lane-brief script and the standing rules block script, relative to the omni plugin root.
    lane_brief_script: str = Field(min_length=1)
    rules_block_script: str = Field(min_length=1)
    #: The plugin root is this many parent directories above the remote-lane runner script file (the unit names the
    #: runner): 4 for ``<root>/skills/remote-lane/scripts/onex_remote_lane.py``.
    runner_root_levels: int = Field(ge=1)
    #: Read by nothing, kept so a deployed overlay that names it still loads.
    ledger_env: str = ""
    #: The lane the fix lane reports to, and the landing lane, ruling lane and ruling stamp section 3a cites.
    parent: str = Field(min_length=1)
    landing_lane: str = Field(min_length=1)
    landing_ruling_lane: str = Field(min_length=1)
    landing_ruling: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
    out_of_scope: str = Field(min_length=1)
    #: The repository the lane works in for the brief's pre-push contract step (``none`` for a lane that names its own).
    repo: str = Field(min_length=1)
    effort: str = Field(min_length=1)
    #: The ROUTE band and its dims (``S2A1R1V2N1C1J1``); the ROUTE score is the sum of the dims.
    route_band: str = Field(pattern=r"^B\d$")
    route_dims: str = Field(pattern=r"^(?:[A-Z]\d){7}$")
    #: Where the check runs (the lane-brief ``--where`` value).
    check_where: str = Field(min_length=1)
    #: Each lane-brief command is given this long. The lab check may wait this long for a free lab slot and is
    #: given this long again on top for its own run.
    command_timeout_seconds: float = Field(gt=0)
    #: A regeneration of the 3a block after a ledger row landed between the read and the check.
    regenerate_attempts: int = Field(ge=1)
    sections: ModelBriefSections


class ModelStoreEnvSetting(_Frozen):
    """One environment name the brief check reads, filled from the secret store when the unit's environment has none."""

    env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    #: The store entry name the value is read from.
    secret: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")


class ModelBriefEnvironment(_Frozen):
    """The environment names the brief check reads and where their values come from when the unit's environment has none."""

    #: The store folder the settings' values are read from.
    folder: str = Field(min_length=1, pattern=r"^/")
    settings: tuple[ModelStoreEnvSetting, ...] = Field(min_length=1)


class ModelSilentHostSettings(_Frozen):
    """The reading of host silence from the fleet record (OMN-27878): where it runs and what it reads.

    Which hosts are required is the manifest's answer, never a list here: a host whose role is read-only or has
    its own drift job switched off (a ``drift_units`` label in ``launchd_disabled``) is not required.
    """

    #: The hosts whose pass raises silent-host items; a pass on any other host does not read the record.
    enabled_hosts: tuple[str, ...] = Field(min_length=1)
    #: The checker's fleet record and the host drift manifest, relative to the registry root.
    fleet_path: str = Field(min_length=1)
    manifest_path: str = Field(min_length=1)
    #: The labels of the drift job itself, as the manifest's ``launchd_disabled`` lists spell them.
    drift_units: tuple[str, ...] = Field(min_length=1)


class ModelDriftOwnerOverlay(_Frozen):
    #: ``inmemory`` records instead of reading files, the ledger and starting lanes; ``runtime`` does all three.
    backend: Literal["inmemory", "runtime"]
    #: The host drift checker's state file.
    state_path: str = Field(min_length=1)
    #: The host's failed-unit record, relative to the registry root: the path the lab alarm delivery contract's
    #: ``config.unit_failure_alarm.open_items_path`` names. Its items get a repair lane like any other open item.
    #: Empty: only the checker's items are read (the deployed overlay adds it in its own change).
    failed_units_path: str = ""
    #: The most lanes one pass starts; a cause past it is deferred and a later pass places it (OMN-28112). Absent: no
    #: limit, which is refused once ``failed_units_path`` is named (one pass would start a lane per failed unit).
    max_lanes_per_pass: int | None = Field(default=None, ge=1)
    #: Cause key -> stamp of the last started dispatch, kept between passes.
    dispatch_record_path: str = Field(min_length=1)
    #: Items of these kinds are the liveness watchdog's, not an owner's (run staleness).
    excluded_kinds: tuple[str, ...]
    excluded_keys: tuple[str, ...]
    alarm: ModelAlarmCells
    policy: ModelAlarmOwnerPolicy
    live_lanes: ModelLiveLanesSettings
    #: The command (argv) that appends one MSG row to the orchestrator; the node adds the row text as its last argument.
    #: Empty: a parked cause is recorded and reported in the pass result only (OMN-27384).
    park_notice_command: tuple[str, ...] = ()
    dispatch: ModelDispatchSettings
    #: Absent: the pass follows no recorded lane up (the deployed overlay adds it in its own change).
    lane_follow_up: ModelLaneFollowUp | None = None
    brief: ModelBriefSettings
    #: The secret store the brief environment's values are read from when the unit's environment has none.
    secret_store: ModelSecretStoreOverlay
    #: The environment names the brief check reads and where their values come from when the unit's environment has none.
    brief_environment: ModelBriefEnvironment
    #: What one pass spends preparing briefs and placing lanes. The unit ends a pass at its ``run_timeout_s`` (600 s),
    #: and a pass that ran into it was killed with no record saved (exit 143 on 2026-12-18, OMN-24239): a lane whose
    #: brief cannot be checked inside what is left waits for the next pass.
    pass_budget_seconds: float = Field(default=480, gt=0)
    #: Absent: the pass reads no fleet record (the deployed overlay adds it in its own change).
    silent_hosts: ModelSilentHostSettings | None = None

    @model_validator(mode="after")
    def _failed_units_need_a_lane_limit(self) -> ModelDriftOwnerOverlay:
        if self.failed_units_path and self.max_lanes_per_pass is None:
            raise ValueError("failed_units_path is named without max_lanes_per_pass")
        return self


def load_overlay(environ: Mapping[str, str] | None = None) -> ModelDriftOwnerOverlay:
    return load_structured_overlay(NODE_NAME, ModelDriftOwnerOverlay, environ)


__all__ = [
    "NODE_NAME",
    "ModelAlarmCells",
    "ModelBriefEnvironment",
    "ModelBriefSections",
    "ModelBriefSettings",
    "ModelDispatchSettings",
    "ModelDriftOwnerOverlay",
    "ModelLaneFollowUp",
    "ModelLiveLanesSettings",
    "ModelSilentHostSettings",
    "ModelStoreEnvSetting",
    "load_overlay",
]
