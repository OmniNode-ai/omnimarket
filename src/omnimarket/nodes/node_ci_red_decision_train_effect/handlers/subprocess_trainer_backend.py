# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the trainer script in the locked environment and read the card with ``nvidia-smi``."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_request import (
    ModelTrainerJob,
    ModelTrainerReport,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.protocols.protocol_decision_trainer import (
    TrainerFailedError,
)

TRAINER_SCRIPT: Final = (
    Path(__file__).resolve().parent.parent / "trainer" / "unsloth_decision_trainer.py"
)
#: The only declared variables the trainer receives, so no token or reporting key reaches it.
_ALLOWED: Final = ("PATH", "HOME", "LANG", "LD_LIBRARY_PATH", "HF_HOME")


def trainer_environment(
    declared: Mapping[str, str], *, gpu_index: int
) -> dict[str, str]:
    """The trainer's whole environment: the allowed declared values; this process's own is not passed."""
    env = {name: declared[name] for name in _ALLOWED if name in declared}
    env.update(
        CUDA_DEVICE_ORDER="PCI_BUS_ID",
        CUDA_VISIBLE_DEVICES=str(gpu_index),
        HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        WANDB_DISABLED="true",
    )
    return env


def _nvidia_smi(timeout_s: int, *query: str) -> list[str] | None:
    try:
        done = subprocess.run(
            ["nvidia-smi", *query, "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.splitlines()


def _process_mib(pid: int, timeout_s: int) -> int:
    for line in _nvidia_smi(timeout_s, "--query-compute-apps=pid,used_memory") or []:
        cells = [c.strip() for c in line.split(",")]
        if len(cells) == 2 and cells[0] == str(pid) and cells[1].isdigit():
            return int(cells[1])
    return 0


class SubprocessTrainerBackend:
    """The production backend: one trainer process per job."""

    def monotonic(self) -> float:
        return time.monotonic()

    def free_memory_mib(self, gpu_index: int, timeout_s: int) -> int | None:
        lines = _nvidia_smi(timeout_s, f"--id={gpu_index}", "--query-gpu=memory.free")
        if not lines or not lines[0].strip().isdigit():
            return None
        return int(lines[0].strip())

    def run(self, job: ModelTrainerJob) -> ModelTrainerReport:
        output = Path(job.output_dir)
        output.mkdir(parents=True, exist_ok=True)
        job_file = output / "job.json"
        report_file = output / "report.json"
        report_file.unlink(missing_ok=True)
        job_file.write_text(job.model_dump_json(), encoding="utf-8")
        env = trainer_environment(job.trainer_env, gpu_index=job.gpu_index)
        deadline = time.monotonic() + job.timeout_s
        peak = 0
        with tempfile.TemporaryFile() as log:
            try:
                process = subprocess.Popen(
                    [
                        job.trainer_python,
                        str(TRAINER_SCRIPT),
                        str(job_file),
                        str(report_file),
                    ],
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            except OSError as exc:
                raise TrainerFailedError(f"trainer did not start: {exc}") from exc
            while process.poll() is None:
                if time.monotonic() > deadline:
                    process.kill()
                    process.wait()
                    raise TrainerFailedError(f"trainer passed {job.timeout_s} s")
                peak = max(peak, _process_mib(process.pid, job.smi_timeout_s))
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=job.smi_poll_s)
            log.seek(max(0, log.seek(0, os.SEEK_END) - 2000))
            tail = log.read().decode("utf-8", errors="replace")
        if process.returncode != 0:
            raise TrainerFailedError(f"trainer exit {process.returncode}: {tail}")
        try:
            raw = json.loads(report_file.read_text(encoding="utf-8"))
            report = ModelTrainerReport.model_validate(raw)
        except (OSError, ValueError, ValidationError) as exc:
            raise TrainerFailedError(f"trainer report unreadable: {exc}") from exc
        return report.model_copy(update={"peak_mib": max(peak, report.peak_mib)})
