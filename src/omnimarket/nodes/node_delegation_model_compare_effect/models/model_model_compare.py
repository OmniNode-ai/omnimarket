# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the scheduled delegation model comparison (OMN-27910)."""

from __future__ import annotations

from importlib.resources import files
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

_BOUNDS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_delegation_model_compare_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["run_bounds"]

# The comparison goes to the dev lane and to no other: a lane flag that names anything else, or none, is refused here.
LANE_FLAG = "--lane"
ONLY_LANE = "dev"

type RunOutcome = Literal["accepted", "rejected", "pin_not_honoured", "no_receipt"]


class ModelQualityTask(BaseModel):
    """One task of the delegation quality set: a class of work and the prompt every backend is asked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str = Field(min_length=1)
    task_type: str = Field(min_length=1)
    prompt: str = Field(min_length=1)


class ModelModelCompareRequest(BaseModel):
    """Which backends to ask, which quality-set tasks, and the delegate command and transport that send each run.

    ``transport_args`` default to the deployed dev lane over the shared bus, so each run is answered by the lane's own
    consumer and lands in the delegation projection. ``task_ids`` empty means the whole set.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_ids: tuple[str, ...] = Field(min_length=1)
    task_ids: tuple[str, ...] = ()
    delegate_command: tuple[str, ...] = Field(
        default=("onex", "delegate"), min_length=1
    )
    transport_args: tuple[str, ...] = (
        "--bus",
        "kafka",
        LANE_FLAG,
        ONLY_LANE,
        "--locus",
        "deployed-lane",
    )
    timeout_seconds: int = Field(default=_BOUNDS["timeout_seconds"], gt=0)

    @model_validator(mode="after")
    def _backends_once_and_dev_lane_only(self) -> Self:
        if len(set(self.backend_ids)) != len(self.backend_ids):
            raise ValueError("a backend id is named once")
        args = self.transport_args
        lanes: list[str] = []
        for i, arg in enumerate(args):
            if arg == LANE_FLAG:
                lanes.append(args[i + 1] if i + 1 < len(args) else "")
            elif arg.startswith(f"{LANE_FLAG}="):
                lanes.append(arg.partition("=")[2])
        if lanes != [ONLY_LANE]:
            raise ValueError(
                f"the transport names the lane {ONLY_LANE} exactly once, never another"
            )
        return self


class ModelCompareRunRecord(BaseModel):
    """What one pinned run came to: its outcome and the numbers its receipt carried."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_id: str
    task_id: str
    task_type: str
    outcome: RunOutcome
    answered_backend: str = ""
    latency_ms: int | None = None
    output_tokens: int | None = None
    run_id: str = ""
    detail: str = ""


class ModelBackendCompareSummary(BaseModel):
    """One backend's runs of the set: how many the quality gate accepted and rejected, and how many never came back."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_id: str
    runs: int
    accepted: int
    rejected: int
    pin_not_honoured: int
    no_receipt: int
    median_latency_ms: float | None = None


class ModelModelCompareResult(BaseModel):
    """Every run, the per-backend summaries and the table; not ok when any run printed no receipt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    no_receipt: int
    runs: tuple[ModelCompareRunRecord, ...]
    summaries: tuple[ModelBackendCompareSummary, ...]
    table: str = ""


__all__: list[str] = [
    "LANE_FLAG",
    "ONLY_LANE",
    "ModelBackendCompareSummary",
    "ModelCompareRunRecord",
    "ModelModelCompareRequest",
    "ModelModelCompareResult",
    "ModelQualityTask",
]
