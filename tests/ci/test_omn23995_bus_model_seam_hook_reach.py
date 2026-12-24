# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus-model seam hook fires for every file that declares a paired bus model.

The pairs are read from the contracts, not listed here, so a model declared in a
new place fails this test until the hook's ``files`` filter reaches it.
"""

from __future__ import annotations

import importlib
import inspect
import re
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_bus_model_seam_check_effect.handlers.handler_bus_model_seam_check import (
    HandlerBusModelSeamCheck,
)
from omnimarket.nodes.node_bus_model_seam_check_effect.models.model_bus_model_seam_check_request import (
    ModelBusModelSeamCheckRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]


def _hook_filter() -> re.Pattern[str]:
    config = yaml.safe_load(
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    hook = next(
        hook
        for repo in config["repos"]
        for hook in repo["hooks"]
        if hook["id"] == "bus-model-seam-check"
    )
    return re.compile(str(hook["files"]))


def _paired_model_files() -> set[str]:
    """Repo-relative files declaring a paired model or one of its in-repo bases."""
    result = HandlerBusModelSeamCheck().handle(
        ModelBusModelSeamCheckRequest(repo_root=str(REPO_ROOT))
    )
    files: set[str] = set()
    for pair in result.pairs:
        for dotted in (pair.producer_model, pair.consumer_model):
            module_name, class_name = dotted.rsplit(".", 1)
            model = getattr(importlib.import_module(module_name), class_name)
            for base in model.__mro__:
                if base.__module__.startswith("omnimarket."):
                    path = Path(inspect.getfile(base)).resolve()
                    files.add(path.relative_to(REPO_ROOT).as_posix())
    return files


def test_the_hook_fires_for_every_file_that_declares_a_paired_model() -> None:
    files = _paired_model_files()
    # Positive control: node-local models are among the paired ones.
    assert any(f.startswith("src/omnimarket/nodes/") for f in files)
    hook_filter = _hook_filter()
    assert sorted(f for f in files if not hook_filter.search(f)) == []


def test_the_hook_fires_when_a_dependency_pin_moves() -> None:
    # A paired model can come from an installed package, which changes with the lock.
    assert _hook_filter().search("uv.lock")
