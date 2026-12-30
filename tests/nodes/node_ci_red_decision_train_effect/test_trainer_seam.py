# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seam to the locked trainer: the subprocess backend, and the recipe against stand-in modules."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_ci_red_decision_train_effect.handlers.subprocess_trainer_backend import (
    SubprocessTrainerBackend,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_request import (
    ModelTrainerJob,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.protocols.protocol_decision_trainer import (
    TrainerFailedError,
)
from omnimarket.nodes.node_ci_red_decision_train_effect.trainer import (
    unsloth_decision_trainer as trainer,
)
from tests.nodes.node_ci_red_decision_train_effect.train_support import (
    write_dataset,
)

pytestmark = pytest.mark.unit


def _job(
    tmp_path: Path, *, mode: str = "smoke", python: str = "unused"
) -> ModelTrainerJob:
    write_dataset(tmp_path / "dataset")
    return ModelTrainerJob.model_validate(
        {
            "mode": mode,
            "base_model": "example/base-4b",
            "base_model_revision": "0" * 40,
            "trainer_python": python,
            "trainer_env": {"PATH": "/usr/bin:/bin"},
            "gpu_index": 0,
            "timeout_s": 60,
            "smi_timeout_s": 5,
            "smi_poll_s": 1,
            "seed": 1,
            "epochs": 2,
            "max_seq_length": 128,
            "train_file": str(tmp_path / "dataset" / "train.jsonl"),
            "calibration_file": str(tmp_path / "dataset" / "calibration.jsonl"),
            "output_dir": str(tmp_path / "out"),
        }
    )


def _fake_interpreter(tmp_path: Path, body: str) -> str:
    path = tmp_path / "python"
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_backend_reads_the_trainer_report(tmp_path: Path) -> None:
    report = json.dumps(
        {
            "library_version": "1",
            "examples_per_second": 3.0,
            "peak_mib": 7,
            "adapter_dir": "a",
        }
    )
    python = _fake_interpreter(tmp_path, f"printf '%s' '{report}' > \"$3\"")
    result = SubprocessTrainerBackend().run(_job(tmp_path, python=python))
    assert (result.examples_per_second, result.peak_mib) == (3.0, 7)


@pytest.mark.parametrize("body", ["echo boom; exit 4", "exit 0"])
def test_backend_refuses_a_failed_or_silent_trainer(tmp_path: Path, body: str) -> None:
    job = _job(tmp_path, python=_fake_interpreter(tmp_path, body))
    with pytest.raises(TrainerFailedError):
        SubprocessTrainerBackend().run(job)


class _Recipe:
    calls: list[str] = []
    rows: list[list[dict[str, Any]]] = []

    @classmethod
    def from_pretrained(cls, name: str, **_kwargs: Any) -> tuple[Any, Any]:
        cls.calls.append(f"load:{Path(name).name}")
        saver = types.SimpleNamespace(
            save_pretrained=lambda _p: cls.calls.append("save")
        )
        return saver, saver

    @classmethod
    def get_peft_model(cls, model: Any, **_kwargs: Any) -> Any:
        return model

    @classmethod
    def build_dataset(cls, rows: Any, _tokenizer: Any, _model: Any) -> tuple[Any, None]:
        cls.rows.append(rows)
        return rows, None

    @classmethod
    def calibrate(cls, _model: Any, _tokenizer: Any, items: Any) -> None:
        cls.calls.append(f"calibrate:{len(items)}")

    @classmethod
    def for_inference(cls, _model: Any) -> None:
        cls.calls.append("for_inference")

    @classmethod
    def predict(cls, *_args: Any) -> None:
        cls.calls.append("predict")


@pytest.fixture
def stand_ins(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    recorded: dict[str, Any] = {}
    _Recipe.calls, _Recipe.rows = [], []
    cuda = types.SimpleNamespace(
        max_memory_reserved=lambda: 3 * 1024 * 1024, empty_cache=lambda: None
    )
    modules = {
        "unsloth": types.SimpleNamespace(
            FastDecisionModel=_Recipe,
            DecisionTrainer=lambda **_kwargs: types.SimpleNamespace(train=lambda: None),
        ),
        "torch": types.SimpleNamespace(cuda=cuda),
        "transformers": types.SimpleNamespace(
            set_seed=lambda _seed: None,
            TrainingArguments=lambda **kwargs: recorded.update(kwargs),
        ),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(trainer.metadata, "version", lambda _name: "9.9")
    return recorded


def test_smoke_trains_twenty_steps_reloads_and_predicts_ten(
    tmp_path: Path, stand_ins: dict[str, Any]
) -> None:
    report = trainer.run(_job(tmp_path).model_dump())
    assert stand_ins["max_steps"] == 20
    assert (stand_ins["report_to"], stand_ins["push_to_hub"]) == ("none", False)
    assert len(_Recipe.rows[0]) == 64
    assert (
        _Recipe.calls
        == ["load:base-4b", "save", "save", "load:adapter", "for_inference"]
        + ["predict"] * 10
    )
    assert (report["library_version"], report["peak_mib"]) == ("9.9", 3)


def test_train_calibrates_before_saving_and_hides_the_label(
    tmp_path: Path, stand_ins: dict[str, Any]
) -> None:
    trainer.run(_job(tmp_path, mode="train").model_dump())
    assert stand_ins["num_train_epochs"] == 2
    assert _Recipe.calls == ["load:base-4b", "calibrate:12", "save", "save"]
    assert len(_Recipe.rows[0]) == 100
    assert all("controller_label" not in row["state"] for row in _Recipe.rows[0])
