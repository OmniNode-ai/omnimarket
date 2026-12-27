# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command, the dataset manifest it names, and the job and report exchanged with the trainer."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_overlay import (
    ModelCiRedDecisionTrainOverlay,
)

EnumTrainOperation = Literal["smoke", "train"]
_SHA256 = r"^[0-9a-f]{64}$"


class ModelDatasetSplit(BaseModel):
    """One JSONL split, by its file name inside the dataset directory."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    file: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*$")
    sha256: str = Field(pattern=_SHA256)


class ModelDatasetSplits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    train: ModelDatasetSplit
    calibration: ModelDatasetSplit
    held_out: ModelDatasetSplit


class ModelDatasetManifest(BaseModel):
    """``manifest.json`` of the dataset directory. Other keys an exporter writes are ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    splits: ModelDatasetSplits


class ModelCiRedDecisionTrainRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Names the run's artifact directory, so it may hold no path separator.
    correlation_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
    #: ``smoke`` measures and gates; ``train`` runs the same gate and then the full run.
    operation: EnumTrainOperation
    dataset_dir: str = Field(min_length=1)
    manifest_sha256: str = Field(pattern=_SHA256)
    overlay: ModelCiRedDecisionTrainOverlay


class ModelTrainerJob(BaseModel):
    """One trainer process. ``output_dir`` receives the adapter."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: EnumTrainOperation
    base_model: str
    base_model_revision: str
    trainer_python: str
    trainer_env: dict[str, str]
    gpu_index: int
    timeout_s: int
    smi_timeout_s: int
    smi_poll_s: int
    seed: int
    epochs: int
    max_seq_length: int
    train_file: str
    calibration_file: str
    output_dir: str


class ModelTrainerReport(BaseModel):
    """What the trainer process measured."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    library_version: str = Field(min_length=1)
    examples_per_second: float
    #: Peak GPU memory of the trainer process.
    peak_mib: int = Field(ge=0)
    adapter_dir: str = Field(min_length=1)
