# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gate and run one training of the red-check decision model.

The order is fixed: dataset hashes, free memory on the card, the readiness smoke, the throughput gate,
then (``train`` only) the full run. Each gate refuses with its own typed reason before the next step.
``handle`` runs the trainer through the subprocess backend; the adapter hash is computed here from the saved files.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from pathlib import Path

from pydantic import ValidationError

from omnimarket.nodes.node_ci_red_decision_train_effect.handlers.subprocess_trainer_backend import (
    SubprocessTrainerBackend,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_receipt import (
    EnumTrainRefusal,
    ModelCiRedDecisionTrainReceipt,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_request import (
    EnumTrainOperation,
    ModelCiRedDecisionTrainRequest,
    ModelDatasetManifest,
    ModelTrainerJob,
    ModelTrainerReport,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.protocols.protocol_decision_trainer import (
    ProtocolDecisionTrainerBackend,
    TrainerFailedError,
)


class _RefusedError(Exception):
    def __init__(self, reason: EnumTrainRefusal, detail: str) -> None:
        super().__init__(detail)
        self.reason: EnumTrainRefusal = reason
        self.detail = detail


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def directory_sha256(root: Path) -> str | None:
    """One hash over every file under ``root``, by relative name and content; ``None`` when empty."""
    files = sorted(p for p in root.rglob("*") if p.is_file())
    if not files:
        return None
    digest = hashlib.sha256()
    for path in files:
        digest.update(
            f"{path.relative_to(root).as_posix()}\0{_sha256(path)}\n".encode()
        )
    return digest.hexdigest()


def verify_dataset(
    request: ModelCiRedDecisionTrainRequest,
) -> tuple[dict[str, str], dict[str, Path], int]:
    """Return the hashes, the split paths and the train split's row count, or refuse."""
    root = Path(request.dataset_dir)
    manifest_path = root / "manifest.json"
    try:
        found = _sha256(manifest_path)
        if found != request.manifest_sha256:
            raise _RefusedError("dataset_hash_mismatch", f"manifest.json is {found}")
        manifest = ModelDatasetManifest.model_validate_json(manifest_path.read_bytes())
        hashes = {"manifest": found}
        paths: dict[str, Path] = {}
        for name, split in (
            ("train", manifest.splits.train),
            ("calibration", manifest.splits.calibration),
            ("held_out", manifest.splits.held_out),
        ):
            paths[name] = root / split.file
            hashes[name] = _sha256(paths[name])
            if hashes[name] != split.sha256:
                raise _RefusedError(
                    "split_hash_mismatch", f"{split.file} is {hashes[name]}"
                )
        with paths["train"].open("rb") as handle:
            rows = sum(1 for line in handle if line.strip())
    except (OSError, ValidationError) as exc:
        raise _RefusedError("dataset_unreadable", str(exc)) from exc
    return hashes, paths, rows


class HandlerCiRedDecisionTrain:
    """``handle(request) -> receipt``; a refusal is a receipt, never a raise."""

    async def handle(
        self, request: ModelCiRedDecisionTrainRequest
    ) -> ModelCiRedDecisionTrainReceipt:
        return await self.handle_with_backend(request, SubprocessTrainerBackend())

    async def handle_with_backend(
        self,
        request: ModelCiRedDecisionTrainRequest,
        trainer_backend: ProtocolDecisionTrainerBackend,
    ) -> ModelCiRedDecisionTrainReceipt:
        # A training run lasts up to hours; it never holds the event loop.
        return await asyncio.to_thread(self._run, request, trainer_backend)

    def _run(
        self,
        request: ModelCiRedDecisionTrainRequest,
        trainer_backend: ProtocolDecisionTrainerBackend,
    ) -> ModelCiRedDecisionTrainReceipt:
        overlay = request.overlay
        seen: dict[str, object] = {}
        try:
            hashes, paths, train_rows = verify_dataset(request)
            seen["dataset_hashes"] = hashes
            free = trainer_backend.free_memory_mib(
                overlay.gpu_index, overlay.smi_timeout_s
            )
            if free is None:
                raise _RefusedError("gpu_unreadable", f"card {overlay.gpu_index}")
            seen["gpu_free_mib"] = free
            if free < overlay.min_free_mib:
                raise _RefusedError(
                    "free_memory_below_floor",
                    f"{free} MiB free, floor {overlay.min_free_mib} MiB",
                )
            started = trainer_backend.monotonic()
            report = self._trainer(trainer_backend, request, paths, "smoke", seen)
            rate = report.examples_per_second
            if not math.isfinite(rate) or rate <= 0:
                raise _RefusedError("smoke_throughput_unmeasured", f"rate {rate}")
            projected = train_rows * overlay.epochs / rate
            seen["projected_train_seconds"] = projected
            if projected > overlay.train_window_s:
                raise _RefusedError(
                    "train_split_will_not_fit_window",
                    f"{projected:.0f} s projected, window {overlay.train_window_s} s",
                )
            if request.operation == "train":
                report = self._trainer(trainer_backend, request, paths, "train", seen)
            seen["wall_seconds"] = trainer_backend.monotonic() - started
            adapter_sha = directory_sha256(Path(report.adapter_dir))
            if adapter_sha is None:
                raise _RefusedError("artifact_missing", report.adapter_dir)
            seen["adapter_dir"] = report.adapter_dir
            seen["adapter_sha256"] = adapter_sha
            if report.peak_mib > overlay.max_train_mib:
                raise _RefusedError(
                    "peak_memory_above_cap",
                    f"{report.peak_mib} MiB, cap {overlay.max_train_mib} MiB",
                )
        except _RefusedError as refusal:
            return self._receipt(request, seen, refusal)
        return self._receipt(request, seen, None)

    def _trainer(
        self,
        trainer_backend: ProtocolDecisionTrainerBackend,
        request: ModelCiRedDecisionTrainRequest,
        paths: dict[str, Path],
        mode: EnumTrainOperation,
        seen: dict[str, object],
    ) -> ModelTrainerReport:
        overlay = request.overlay
        job = ModelTrainerJob(
            mode=mode,
            base_model=overlay.base_model,
            base_model_revision=overlay.base_model_revision,
            trainer_python=overlay.trainer_python,
            trainer_env=overlay.trainer_env,
            gpu_index=overlay.gpu_index,
            timeout_s=overlay.trainer_timeout_s,
            smi_timeout_s=overlay.smi_timeout_s,
            smi_poll_s=overlay.smi_poll_s,
            seed=overlay.seed,
            epochs=overlay.epochs,
            max_seq_length=overlay.max_seq_length,
            train_file=str(paths["train"]),
            calibration_file=str(paths["calibration"]),
            output_dir=str(Path(overlay.artifact_root) / request.correlation_id / mode),
        )
        try:
            report = trainer_backend.run(job)
        except TrainerFailedError as exc:
            raise _RefusedError("trainer_failed", str(exc)) from exc
        seen["library_version"] = report.library_version
        seen["examples_per_second"] = (
            report.examples_per_second
            if math.isfinite(report.examples_per_second)
            else None
        )
        seen["peak_mib"] = report.peak_mib
        return report

    def _receipt(
        self,
        request: ModelCiRedDecisionTrainRequest,
        seen: dict[str, object],
        refusal: _RefusedError | None,
    ) -> ModelCiRedDecisionTrainReceipt:
        return ModelCiRedDecisionTrainReceipt.model_validate(
            {
                **seen,
                "correlation_id": request.correlation_id,
                "operation": request.operation,
                "ok": refusal is None,
                "reason": refusal.reason if refusal else None,
                "detail": refusal.detail if refusal else "",
                "base_model": request.overlay.base_model,
                "base_model_revision": request.overlay.base_model_revision,
                "seed": request.overlay.seed,
            }
        )


__all__ = [
    "HandlerCiRedDecisionTrain",
    "directory_sha256",
    "verify_dataset",
]
