# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC4: no hub upload call is reachable from the handler, the trainer it spawns included."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from omnimarket.nodes.node_ci_red_decision_train_effect.handlers.subprocess_trainer_backend import (
    TRAINER_SCRIPT,
    trainer_environment,
)

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[3] / "src"
_NODE = _SRC / "omnimarket" / "nodes" / "node_ci_red_decision_train_effect"
_FORBIDDEN = (
    "push_to_hub",
    "upload_file",
    "upload_folder",
    "upload_large_folder",
    "create_repo",
    "create_commit",
    "HfApi",
    "huggingface_hub",
)


def upload_uses(source: str) -> list[str]:
    """Every name, attribute, import or string in ``source`` that reaches a hub upload."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Name):
            names = [node.id]
        elif isinstance(node, ast.Attribute):
            names = [node.attr]
        elif isinstance(node, ast.alias):
            names = [node.name]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names = [node.value]
        elif (
            isinstance(node, ast.keyword)
            and node.arg == "push_to_hub"
            and not (isinstance(node.value, ast.Constant) and node.value.value is False)
        ):
            names = ["push_to_hub"]
        found += [n for n in names if n.startswith(_FORBIDDEN)]
    return found


def reachable_sources(start: Path) -> set[Path]:
    """``start`` and every omnimarket module it imports, followed transitively."""
    seen: set[Path] = set()
    queue = [start]
    while queue:
        path = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            modules: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
                modules += [f"{node.module}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                modules = [a.name for a in node.names]
            for module in modules:
                if module.startswith("omnimarket."):
                    candidate = _SRC.joinpath(*module.split(".")).with_suffix(".py")
                    if candidate.is_file():
                        queue.append(candidate)
    return seen


@pytest.mark.parametrize(
    "snippet",
    [
        "model.push_to_hub('x')",
        "model.push_to_hub_merged('x', t)",
        "from huggingface_hub import HfApi",
        "getattr(model, 'push_to_hub')('x')",
        "TrainingArguments(push_to_hub=True)",
    ],
)
def test_the_scanner_sees_an_upload(snippet: str) -> None:
    assert upload_uses(snippet)


def test_no_upload_reachable_from_the_handler() -> None:
    handler = _NODE / "handlers" / "handler_ci_red_decision_train.py"
    reached = reachable_sources(handler) | reachable_sources(TRAINER_SCRIPT)
    reached |= set(_NODE.rglob("*.py"))
    assert TRAINER_SCRIPT in reached
    assert {
        str(p): u for p in reached if (u := upload_uses(p.read_text("utf-8")))
    } == {}


def test_trainer_environment_carries_no_hub_token_and_no_reporting() -> None:
    env = trainer_environment(
        {"PATH": "/bin", "HF_TOKEN": "synthetic", "WANDB_API_KEY": "synthetic"},
        gpu_index=1,
    )
    assert "HF_TOKEN" not in env
    assert "WANDB_API_KEY" not in env
    assert env["HF_HUB_DISABLE_IMPLICIT_TOKEN"] == "1"
    assert env["WANDB_DISABLED"] == "true"
    assert env["CUDA_VISIBLE_DEVICES"] == "1"
