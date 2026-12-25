# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Unsloth decision-model recipe, run by the locked trainer environment's interpreter.

``python unsloth_decision_trainer.py <job.json> <report.json>``. Unsloth, torch and transformers are
loaded by name because omnimarket never depends on them. ``smoke`` trains 20 steps on 64 examples,
saves, reloads and predicts 10. ``train`` trains the split, calibrates and saves. Everything is saved
locally.
"""

from __future__ import annotations

import gc
import importlib
import json
import sys
import time
from importlib import metadata
from pathlib import Path
from typing import Any

QUESTION_NAME = "red_class"
QUESTIONS: dict[str, Any] = {
    QUESTION_NAME: {
        "type": "choice",
        "instructions": "Which class is this red check?",
        "criteria": {
            "shared_cause": "the same cause turns this check red on several pull requests",
            "flaky_or_base": "a runner, a cancelled producer, a flake or the base branch made it red",
            "real_failure": "this pull request's own change made it red",
        },
    }
}
SMOKE_STEPS = 20
SMOKE_EXAMPLES = 64
SMOKE_PREDICT = 10
BATCH_SIZE = 2
ACCUMULATION = 4


def decision_rows(path: str) -> list[dict[str, Any]]:
    """One recipe row per line that carries a controller label; the label is never part of the state."""
    rows: list[dict[str, Any]] = []
    with Path(path).open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            example = json.loads(line)
            label = example.get("controller_label")
            if label is None:
                continue
            rows.append(
                {
                    "state": json.dumps(example["features"], sort_keys=True),
                    "questions": QUESTIONS,
                    "gold": {QUESTION_NAME: label},
                }
            )
    return rows


def run(job: dict[str, Any]) -> dict[str, Any]:
    unsloth = importlib.import_module("unsloth")  # imported before transformers
    torch = importlib.import_module("torch")
    transformers = importlib.import_module("transformers")
    recipe = unsloth.FastDecisionModel
    smoke = job["mode"] == "smoke"
    output = Path(job["output_dir"])
    adapter_dir = output / "adapter"
    transformers.set_seed(job["seed"])

    model, tokenizer = recipe.from_pretrained(
        job["base_model"],
        revision=job["base_model_revision"],
        max_seq_length=job["max_seq_length"],
        load_in_4bit=True,
    )
    model = recipe.get_peft_model(
        model, r=16, lora_alpha=16, lora_dropout=0.0, random_state=job["seed"]
    )
    rows = decision_rows(job["train_file"])
    if smoke:
        rows = rows[:SMOKE_EXAMPLES]
    items, _ = recipe.build_dataset(rows, tokenizer, model)
    length: dict[str, Any] = (
        {"max_steps": SMOKE_STEPS} if smoke else {"num_train_epochs": job["epochs"]}
    )
    arguments = transformers.TrainingArguments(
        output_dir=str(output / "checkpoints"),
        per_device_train_batch_size=BATCH_SIZE,
        gradient_accumulation_steps=ACCUMULATION,
        learning_rate=2e-5,
        lr_scheduler_type="cosine",
        seed=job["seed"],
        report_to="none",
        push_to_hub=False,
        save_strategy="no",
        **length,
    )
    trainer = unsloth.DecisionTrainer(
        model=model,
        args=arguments,
        train_dataset=items,
        processing_class=tokenizer,
    )
    started = time.monotonic()
    trainer.train()
    seconds = time.monotonic() - started
    examples = (
        SMOKE_STEPS * BATCH_SIZE * ACCUMULATION if smoke else len(items) * job["epochs"]
    )

    if not smoke:
        held, _ = recipe.build_dataset(
            decision_rows(job["calibration_file"]), tokenizer, model
        )
        recipe.calibrate(model, tokenizer, held)
    model.save_pretrained(str(adapter_dir))
    tokenizer.save_pretrained(str(adapter_dir))
    peak_bytes = torch.cuda.max_memory_reserved()

    if smoke:
        del trainer, model
        gc.collect()
        torch.cuda.empty_cache()
        model, tokenizer = recipe.from_pretrained(str(adapter_dir), load_in_4bit=True)
        recipe.for_inference(model)
        for row in rows[:SMOKE_PREDICT]:
            recipe.predict(model, tokenizer, row["state"], QUESTIONS)
        peak_bytes = max(peak_bytes, torch.cuda.max_memory_reserved())

    return {
        "library_version": metadata.version("unsloth"),
        "examples_per_second": examples / seconds,
        "peak_mib": int(peak_bytes) // (1024 * 1024),
        "adapter_dir": str(adapter_dir),
    }


def main(argv: list[str]) -> int:
    job_path, report_path = argv
    report = run(json.loads(Path(job_path).read_text(encoding="utf-8")))
    Path(report_path).write_text(json.dumps(report), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
