# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Requests and decisions for placing a lab work unit on advertising hosts."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostsTable

LAB_WORK_WEIGHT_ENV = "ONEX_LAB_WORK_WEIGHT"
#: ``test-folder:<repo>:<folder>``, advertised by a host whose clone of the repository holds a test folder that needs a
#: tool of its own (OMN-28167).
TEST_FOLDER_TOOL_PREFIX = "test-folder:"


class EnumPlacementDecision(StrEnum):
    PLACED = "placed"
    REFUSED = "refused"


class EnumRefusalReason(StrEnum):
    COULD_NOT_CHECK = "could_not_check"
    OVER_CAPACITY = "over_capacity"
    MISSING_TOOLS = "missing_tools"
    HOST_TABLE = "host_table"
    #: A unit declared the gh-login need (OMN-27153): a defect, refused on every host.
    GH_LOGIN_DEFECT = "gh_login_defect"
    #: Every fresh host is refused for disk, run root or clone (OMN-27764): named, not the host-table cause.
    DISK_WATERMARK = "disk_watermark"
    RUN_ROOT = "run_root"
    CLONE = "clone"
    #: The unit needs a current test environment for a repository and the host reads out of date, or has no
    #: reading of it (OMN-28225).
    TEST_ENVIRONMENT_STALE = "test_environment_stale"
    TEST_ENVIRONMENT_UNKNOWN = "test_environment_unknown"
    #: A shared admission limit could not be read from the settings store; the detail names each key (OMN-28225).
    ADMISSION_LIMITS_UNREAD = "admission_limits_unread"

    @property
    def hosts_unjudged(self) -> bool:
        """True when a reading or a limit could not be had, so no host was judged against it."""
        return self.value in ("could_not_check", "admission_limits_unread")


class ModelHostVerdict(BaseModel):
    """Why one host was or was not eligible."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_name: str
    eligible: bool
    reason: str
    load_per_core: float
    mem_available_gb: float
    age_seconds: float
    #: The typed cause, set for a disk, run root, clone or test environment refusal.
    cause: EnumRefusalReason | None = None


class ModelPlacement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: EnumPlacementDecision
    host_name: str = ""
    refusal: EnumRefusalReason | None = None
    verdicts: list[ModelHostVerdict]
    detail: str = ""
    replaced_from: str = ""

    @property
    def placed(self) -> bool:
        return self.decision is EnumPlacementDecision.PLACED

    def describe(self) -> str:
        lines = [
            f"placement: {self.decision.value}"
            + (f" on {self.host_name}" if self.host_name else "")
            + (f" ({self.refusal.value})" if self.refusal else "")
        ]
        lines.extend(
            f"  {v.host_name}: {'ELIGIBLE' if v.eligible else v.reason} "
            f"load/core={v.load_per_core:.2f} free={v.mem_available_gb:.1f}GB "
            f"age={v.age_seconds:.0f}s"
            for v in self.verdicts
        )
        if self.replaced_from:
            lines.append(f"  re-placed: {self.replaced_from} did not take the unit")
        if self.detail:
            lines.append(self.detail)
        return "\n".join(lines)


class ModelLabPoolPlaceRequest(BaseModel):
    """Advertisements, evaluation time and unit constraints for one placement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    advertisements: tuple[ModelHostCapacityAdvertisement, ...]
    evaluated_at: datetime
    repo: str = ""
    kind: str = "other"
    #: The lane sending the unit: a host under a lease takes only the units of the lane that holds it (OMN-28167).
    lane: str = ""
    #: The unit's command words, read for the tools its test run needs (OMN-28167).
    command: tuple[str, ...] = ()
    weight: str | None = None
    #: The caller's own load bar. Unset: the shared admission limits judge load and pressure (OMN-28225).
    max_load_per_core: float | None = None
    #: The caller's own memory floor. Unset: the shared admission limits judge free memory and swap-out. A host
    #: row's own ``min_free_gb`` replaces either floor.
    min_free_bytes: int | None = None
    #: The repository whose test environment the unit needs current on its host; empty states no need.
    test_environment_repo: str = ""
    need_tools: tuple[str, ...] = ()
    #: The requested host. It is a preference (OMN-21470): when it reads down, or is refused for a drain, a capacity
    #: reading or full unit slots, the unit is judged against every host and ``replaced_from`` names it. A down host is
    #: given up whatever ``read_only`` and ``strict_host`` say.
    only_host: str | None = None
    #: The unit may run on ``only_host`` and nowhere else: a drain, capacity or slot refusal there refuses the unit.
    strict_host: bool = False
    #: Hosts the caller asked to be left alone (OMN-28225): no unit of this request is placed on them.
    avoid_hosts: tuple[str, ...] = ()
    #: The unit declares it writes nothing on the host (OMN-27399). Together with ``only_host`` it passes a host that
    #: is past its disk page mark; a writing unit, or a read-only unit not pinned to the host, is still refused there.
    read_only: bool = False
    table: ModelLabHostsTable | None = None
    #: Hosts the drain verb (node_host_drain_effect, OMN-22905) has set draining: no new unit is placed on them.
    draining_hosts: tuple[str, ...] = ()
    #: Hosts the host-down reading (node_host_down_reading_effect, OMN-23984) reads down: no unit is placed on them.
    down_hosts: tuple[str, ...] = ()


__all__ = [
    "LAB_WORK_WEIGHT_ENV",
    "EnumPlacementDecision",
    "EnumRefusalReason",
    "ModelHostVerdict",
    "ModelLabPoolPlaceRequest",
    "ModelPlacement",
]
