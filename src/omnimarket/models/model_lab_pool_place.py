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

DEFAULT_MAX_LOAD_PER_CORE = 0.75
DEFAULT_MIN_FREE_BYTES = 4 * 1024**3
LAB_WORK_WEIGHT_ENV = "ONEX_LAB_WORK_WEIGHT"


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


class ModelHostVerdict(BaseModel):
    """Why one host was or was not eligible."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_name: str
    eligible: bool
    reason: str
    load_per_core: float
    mem_available_gb: float
    age_seconds: float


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
            lines.append(f"  re-placed: {self.replaced_from} reads down")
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
    weight: str | None = None
    max_load_per_core: float = DEFAULT_MAX_LOAD_PER_CORE
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES
    need_tools: tuple[str, ...] = ()
    only_host: str | None = None
    #: The unit declares it writes nothing on the host (OMN-27399). Together with ``only_host`` it passes a host that
    #: is past its disk page mark; a writing unit, or a read-only unit not pinned to the host, is still refused there.
    read_only: bool = False
    table: ModelLabHostsTable | None = None
    #: Hosts the drain verb (node_host_drain_effect, OMN-22905) has set draining: no new unit is placed on them.
    draining_hosts: tuple[str, ...] = ()
    #: Hosts the host-down reading (node_host_down_reading_effect, OMN-23984) reads down: no unit is placed on them.
    down_hosts: tuple[str, ...] = ()


__all__ = [
    "DEFAULT_MAX_LOAD_PER_CORE",
    "DEFAULT_MIN_FREE_BYTES",
    "LAB_WORK_WEIGHT_ENV",
    "EnumPlacementDecision",
    "EnumRefusalReason",
    "ModelHostVerdict",
    "ModelLabPoolPlaceRequest",
    "ModelPlacement",
]
