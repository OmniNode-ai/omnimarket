# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The kept layout request and target, and ways to run and import what a layout writes (OMN-28771)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeResult,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelNodeFrameLayoutRequest,
)

DATA = Path(__file__).parent / "layout_data"
REPO = Path(__file__).parents[3]
NODE = "node_projection_request_noop_compute"
HANDLER_CLASS = "HandlerProjectionRequestNoopCompute"


def kept_request() -> dict[str, Any]:
    return copy.deepcopy(json.loads((DATA / "kept_request.json").read_text("utf-8")))


def kept_target() -> dict[str, str]:
    target: dict[str, str] = json.loads((DATA / "kept_target.json").read_text("utf-8"))
    return target


def lay_out(request: dict[str, Any]) -> ModelNodeFrameComputeResult:
    """Validate the request the way a caller's JSON arrives and run the operation."""
    # Imported here so that a fault of the binding fails a named test, not collection.
    from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_layout import (
        HandlerNodeFrameLayout,
    )

    model = ModelNodeFrameLayoutRequest.model_validate_json(json.dumps(request))
    return HandlerNodeFrameLayout().handle(model)


def files_of(result: ModelNodeFrameComputeResult) -> dict[str, str]:
    return {item.relative_path: item.content for item in result.files}


def digest_of(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def write_tree(root: Path, files: dict[str, str]) -> None:
    for path, content in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


_OVERLAY = """\
import importlib, pathlib, sys
import omnimarket, omnimarket.models, omnimarket.nodes, omnimarket.protocols
base = pathlib.Path(sys.argv[1]) / "src" / "omnimarket"
folders = [base, *base.rglob("*")]
for folder in sorted(p for p in folders if p.is_dir() and p.name != "__pycache__"):
    name = ".".join(("omnimarket", *folder.relative_to(base).parts))
    try:
        package = importlib.import_module(name)
    except ModuleNotFoundError:
        continue
    package.__path__.insert(0, str(folder))
for name in sys.argv[2].split(","):
    importlib.import_module(name)
"""


def interpreter_env(**extra: str) -> dict[str, str]:
    """This process's environment, with the repository first on the import path."""
    inherited = os.environ.get("PYTHONPATH", "")
    path = os.pathsep.join((str(REPO / "src"), str(REPO), inherited))
    return {**os.environ, "PYTHONPATH": path, **extra}


def import_written(
    root: Path, modules: Sequence[str], then: str = ""
) -> subprocess.CompletedProcess[str]:
    """Import written modules in the given order in a fresh interpreter, then run ``then``."""
    return subprocess.run(
        [sys.executable, "-c", _OVERLAY + then, str(root), ",".join(modules)],
        capture_output=True,
        text=True,
        check=False,
        env=interpreter_env(),
        cwd=root,
    )


def module_names(files: dict[str, str]) -> list[str]:
    return [
        path.removeprefix("src/").removesuffix(".py").replace("/", ".")
        for path in files
        if path.endswith(".py")
    ]


def formatter_faults(root: Path, files: dict[str, str]) -> str:
    """What the repository's formatter and import order would change in the written Python."""
    paths = [str(root / path) for path in files if path.endswith(".py")]
    settings = [
        "--no-cache",
        "--config",
        str(REPO / "pyproject.toml"),
        "--config",
        "lint.isort.known-first-party=['omnimarket']",
    ]
    faults = ""
    for command in (["format", "--check", "--diff"], ["check", "--select", "I,F"]):
        done = subprocess.run(
            [sys.executable, "-m", "ruff", *command, *settings, *paths],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            faults += done.stdout + done.stderr
    return faults
