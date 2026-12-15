# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick unit's contract block and the result of a schedule verb."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_live_settings import (
    SEAM_KEYS,
    ModelFloorFillLiveSettings,
)

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"


class ModelFloorFillUnitEnvironment(BaseModel):
    """The names of the three variables the live unit carries (the contract's ``schedule.unit_environment``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_append_command: str = Field(min_length=1)
    workspace_config_root: str = Field(min_length=1)
    overlay_roots: str = Field(min_length=1)

    def names(self) -> tuple[str, ...]:
        return (
            self.ledger_append_command,
            self.workspace_config_root,
            self.overlay_roots,
        )


class ModelFloorFillLiveSeamDefaults(BaseModel):
    """The contract's ``schedule.live_seam_defaults``: what the install fills into a seam key the overlay left out.

    ``pool_snapshot_path`` and ``andon_state_dir`` are relative to the registry root the install runs against.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pool_snapshot_path: str = Field(min_length=1)
    pool_record_suffix: str = Field(min_length=1)
    pool_snapshot_max_age_seconds: int = Field(gt=0)
    pool_engine: str = Field(min_length=1)
    mint_timeout_seconds: float = Field(gt=0)
    andon_state_dir: str = Field(min_length=1)

    def filled(
        self, live: ModelFloorFillLiveSettings, root: Path
    ) -> ModelFloorFillLiveSettings:
        """``live`` with each unset seam key taken from these defaults; a key the overlay set is kept."""
        update: dict[str, object] = {}
        for name in SEAM_KEYS:
            if getattr(live, name) is not None:
                continue
            value = getattr(self, name)
            update[name] = (
                str(root / value)
                if name in ("pool_snapshot_path", "andon_state_dir")
                else value
            )
        return live.model_copy(update=update)


class ModelFloorFillSchedule(BaseModel):
    """The contract's ``schedule`` block: the unit's name, its deadline, the dispatch venv it runs in and the live
    unit's environment (which host row cells build it)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit_name: str = Field(min_length=1)
    timeout_seconds: int = Field(ge=1)
    dispatch_venv: str = Field(min_length=1)
    ledger_append_entry: str = Field(min_length=1)
    unit_environment: ModelFloorFillUnitEnvironment
    live_seam_defaults: ModelFloorFillLiveSeamDefaults


class ModelFloorFillScheduleResult(BaseModel):
    """What a schedule verb prints and exits with."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int = Field(ge=0)
    stdout: str = ""
    stderr: str = ""


def load_floor_fill_schedule(path: Path = CONTRACT_PATH) -> ModelFloorFillSchedule:
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelFloorFillSchedule.model_validate(contract["schedule"])


__all__: list[str] = [
    "CONTRACT_PATH",
    "ModelFloorFillLiveSeamDefaults",
    "ModelFloorFillSchedule",
    "ModelFloorFillScheduleResult",
    "ModelFloorFillUnitEnvironment",
    "load_floor_fill_schedule",
]
