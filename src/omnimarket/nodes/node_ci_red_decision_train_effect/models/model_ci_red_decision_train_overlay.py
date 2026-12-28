# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every host value and bound of one training run. The node holds none of them and reads no file for them."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCiRedDecisionTrainOverlay(BaseModel):
    """Carried in the request; ``overlay.example.yaml`` shows synthetic values."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_model: str = Field(min_length=1)
    #: A full commit sha, so the receipt names the exact base weights.
    base_model_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    #: The interpreter of the locked trainer environment on the GPU host.
    trainer_python: str = Field(min_length=1)
    #: The trainer's ``PATH``, ``HOME``, ``LANG``, ``LD_LIBRARY_PATH`` and ``HF_HOME``; other names are dropped.
    trainer_env: dict[str, str]
    #: Each run writes under ``<artifact_root>/<correlation_id>``.
    artifact_root: str = Field(min_length=1)
    gpu_index: int = Field(ge=0)
    min_free_mib: int = Field(gt=0)
    max_train_mib: int = Field(gt=0)
    train_window_s: int = Field(gt=0)
    #: Bound on one trainer process.
    trainer_timeout_s: int = Field(gt=0)
    #: Bound on one ``nvidia-smi`` read.
    smi_timeout_s: int = Field(gt=0)
    #: How often the trainer process's GPU memory is sampled.
    smi_poll_s: int = Field(gt=0)
    seed: int = Field(ge=0)
    epochs: int = Field(gt=0)
    max_seq_length: int = Field(gt=0)
