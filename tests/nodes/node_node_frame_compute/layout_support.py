# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The kept layout request and target, and ways to run and import what a layout writes (OMN-28771)."""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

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


def lay_out_declared(request: dict[str, Any]) -> ModelNodeFrameComputeResult:
    """Ask the handler that the node's contract binds in process."""
    contract = REPO / "src/omnimarket/nodes/node_node_frame_compute/contract.yaml"
    binding = yaml.safe_load(contract.read_text("utf-8"))["in_process_handlers"]
    declared = binding["frame_layout"]["handler"]
    handler = getattr(importlib.import_module(declared["module"]), declared["class"])()
    result: ModelNodeFrameComputeResult = handler.handle(
        ModelNodeFrameLayoutRequest.model_validate_json(json.dumps(request))
    )
    return result


LAMP_TYPES = "src/omnimarket/models/model_lamp_toy.py"
LAMP_PROTOCOL = "src/omnimarket/protocols/protocol_lamp_toy.py"


def lamp_request() -> dict[str, Any]:
    """A small invented request: one enum, one record with a defaulted, aliased field."""
    signature = "def pick_shade(facts: ModelLampFacts) -> ModelLampChoice:"
    doc = '''    """Answer the shade of the facts."""\n'''
    protocol_source = (
        "from __future__ import annotations\n\n"
        "from enum import StrEnum\nfrom typing import Protocol\n\n"
        "from pydantic import BaseModel\n\n\n"
        'class EnumLampMood(StrEnum):\n    CALM = "calm"\n\n\n'
        "class ModelLampFacts(BaseModel):\n    mood: EnumLampMood\n\n\n"
        'class ModelLampChoice(BaseModel):\n    shade: str = "amber"\n\n\n'
        "class LampShade(Protocol):\n"
        "    def pick_shade(self, facts: ModelLampFacts) -> ModelLampChoice:\n"
        + doc.replace("    ", "        ", 1)
        + "        ...\n"
    )
    body = f"{signature}\n{doc}    return ModelLampChoice()\n"
    return {
        "frame": {
            "node_name": "LampShadeCompute",
            "node_kind": "compute",
            "protocol_name": "LampShade",
            "protocol_source": protocol_source,
            "bodies": [{"name": "pick_shade", "source": body}],
        },
        "types_files": [
            {
                "path": LAMP_TYPES,
                "docstring": "What a lamp is told and what it answers.",
                "names": [
                    "EnumLampMood",
                    "ModelLampFacts",
                    "ModelLampChoice",
                    "ModelLampShadeComputeRequest",
                    "ModelLampShadeComputeResult",
                ],
            }
        ],
        "protocol_files": [
            {
                "path": LAMP_PROTOCOL,
                "docstring": "The service that picks a shade.",
                "name": "ProtocolLampShade",
                "class_docstring": "One method: the handler's ``handle``.",
                "handler_class": "HandlerLampShadeCompute",
                "runtime_checkable": True,
            }
        ],
        "existing": [{"name": "SHADE_KEY", "module": "omnimarket.enums.enum_lamp"}],
        "aliases": [
            {"record": "ModelLampChoice", "field": "shade", "constant": "SHADE_KEY"}
        ],
        "handler_exports": ["HandlerLampShadeCompute"],
        "documents": None,
        "body_digests": [{"name": "pick_shade", "sha256": digest_of(body)}],
        "adapter_reference": "omnimarket.lamp:PluginLamp",
        "entry_names": ["lamp_shade"],
    }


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
