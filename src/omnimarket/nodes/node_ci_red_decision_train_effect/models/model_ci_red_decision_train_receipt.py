# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The receipt of one smoke or training run, refused or not."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_request import (
    EnumTrainOperation,
)

EnumTrainRefusal = Literal[
    "dataset_unreadable",
    "dataset_hash_mismatch",
    "split_hash_mismatch",
    "gpu_unreadable",
    "free_memory_below_floor",
    "trainer_failed",
    "smoke_throughput_unmeasured",
    "train_split_will_not_fit_window",
    "artifact_missing",
    "peak_memory_above_cap",
]


class ModelCiRedDecisionTrainReceipt(BaseModel):
    """``ok`` is false exactly when ``reason`` is set. A field not reached by the run is ``None``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    operation: EnumTrainOperation
    ok: bool
    reason: EnumTrainRefusal | None = None
    detail: str = ""
    base_model: str
    base_model_revision: str
    seed: int
    library_version: str | None = None
    #: sha256 of the manifest and of each split, keyed by name.
    dataset_hashes: dict[str, str] = {}
    gpu_free_mib: int | None = None
    wall_seconds: float | None = None
    peak_mib: int | None = None
    examples_per_second: float | None = None
    projected_train_seconds: float | None = None
    adapter_dir: str | None = None
    #: Covers every file of the saved directory: adapter, head and calibration together.
    adapter_sha256: str | None = None
