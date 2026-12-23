# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Synthetic dataset, overlay and recorded trainer backend for the train node tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from omnimarket.nodes.node_ci_red_decision_train_effect.handlers.handler_ci_red_decision_train import (
    HandlerCiRedDecisionTrain,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_overlay import (
    ModelCiRedDecisionTrainOverlay,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_receipt import (
    ModelCiRedDecisionTrainReceipt,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_request import (
    ModelCiRedDecisionTrainRequest,
    ModelTrainerJob,
    ModelTrainerReport,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.protocols.protocol_decision_trainer import (
    ProtocolDecisionTrainerBackend,
)

LABELS = ("shared_cause", "flaky_or_base", "real_failure")
SPLIT_SIZES = {"train": 100, "calibration": 12, "held_out": 8}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_dataset(root: Path) -> str:
    """Write three splits and their manifest; return the manifest's sha256."""
    root.mkdir(parents=True, exist_ok=True)
    splits: dict[str, dict[str, str]] = {}
    for name, size in SPLIT_SIZES.items():
        path = root / f"{name}.jsonl"
        path.write_text(
            "".join(
                json.dumps(
                    {
                        "key": f"{name}-{i}",
                        "features": {"check": "lint", "attempt": i},
                        "controller_label": LABELS[i % 3],
                    }
                )
                + "\n"
                for i in range(size)
            ),
            encoding="utf-8",
        )
        splits[name] = {"file": path.name, "sha256": sha256_file(path)}
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"splits": splits}), encoding="utf-8")
    return sha256_file(manifest)


def overlay(tmp_path: Path, **changes: object) -> ModelCiRedDecisionTrainOverlay:
    values: dict[str, object] = {
        "base_model": "example/base-4b",
        "base_model_revision": "0" * 40,
        "trainer_python": "/nonexistent/trainer/bin/python",
        "trainer_env": {"PATH": "/usr/bin:/bin"},
        "artifact_root": str(tmp_path / "artifacts"),
        "gpu_index": 0,
        "min_free_mib": 16384,
        "max_train_mib": 20000,
        "train_window_s": 3600,
        "trainer_timeout_s": 7200,
        "smi_timeout_s": 30,
        "smi_poll_s": 1,
        "seed": 3407,
        "epochs": 1,
        "max_seq_length": 2048,
    }
    values.update(changes)
    return ModelCiRedDecisionTrainOverlay.model_validate(values)


def request(
    tmp_path: Path,
    *,
    operation: str = "train",
    manifest_sha256: str | None = None,
    **overlay_changes: object,
) -> ModelCiRedDecisionTrainRequest:
    written = write_dataset(tmp_path / "dataset")
    return ModelCiRedDecisionTrainRequest.model_validate(
        {
            "correlation_id": "c-1",
            "operation": operation,
            "dataset_dir": str(tmp_path / "dataset"),
            "manifest_sha256": manifest_sha256 or written,
            "overlay": overlay(tmp_path, **overlay_changes),
        }
    )


class RecordedBackend:
    """Stands where the GPU trainer stands: records each call and writes a small adapter."""

    def __init__(
        self,
        *,
        free_mib: int | None = 30000,
        examples_per_second: float = 2.0,
        peak_mib: int = 14000,
        ticks: tuple[float, ...] = (0.0, 1.0),
    ) -> None:
        self.ticks = iter(ticks)
        self.free_mib = free_mib
        self.examples_per_second = examples_per_second
        self.peak_mib = peak_mib
        self.calls: list[str] = []

    def monotonic(self) -> float:
        return next(self.ticks)

    def free_memory_mib(self, gpu_index: int, timeout_s: int) -> int | None:
        return self.free_mib

    def run(self, job: ModelTrainerJob) -> ModelTrainerReport:
        self.calls.append(job.mode)
        adapter = Path(job.output_dir) / "adapter"
        adapter.mkdir(parents=True, exist_ok=True)
        (adapter / "adapter_model.safetensors").write_bytes(job.mode.encode())
        return ModelTrainerReport(
            library_version="2026.12.1",
            examples_per_second=self.examples_per_second,
            peak_mib=self.peak_mib,
            adapter_dir=str(adapter),
        )


class HandlerWithBackend:
    """The handler's gated run with the recorded backend in place of the subprocess one."""

    def __init__(self, backend: ProtocolDecisionTrainerBackend) -> None:
        self.backend = backend

    async def handle(
        self, command: ModelCiRedDecisionTrainRequest
    ) -> ModelCiRedDecisionTrainReceipt:
        return await HandlerCiRedDecisionTrain().handle_with_backend(
            command, self.backend
        )


def handler_with(backend: ProtocolDecisionTrainerBackend) -> HandlerWithBackend:
    return HandlerWithBackend(backend)
