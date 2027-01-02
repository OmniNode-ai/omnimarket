# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The placement the refusal names for a contract read passes all four architecture checks (OMN-28642).

Each case plants a contract read that the ratchet refuses, moves the read to the placement the refusal names and
runs the ratchet, the handler injection check, the file shape check and the node shape check on the result.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.nodes.node_canonical_file_shape_check_compute import (
    runtime_canonical_file_shape_check as file_shape,
)
from omnibase_core.validation.validator_handler_di import ValidatorHandlerDi
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelCanonicalArchitectureCheckRequest,
)
from omnimarket.nodes.node_canonical_architecture_check_compute.handlers.handler_canonical_architecture_check_compute import (
    HandlerCanonicalArchitectureCheckCompute,
)
from omnimarket.nodes.node_shape_ratchet_effect.handlers.shape_breaks import (
    ShapeBreaks,
)
from omnimarket.nodes.node_shape_ratchet_effect.overlay import load_policy

pytestmark = pytest.mark.unit

POLICY = yaml.safe_load(
    (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_canonical_architecture_facts_effect/contract.yaml"
    ).read_text(encoding="utf-8")
)["config"]["architecture_facts"]["policy"]

NODE = "src/omnimarket/nodes/node_x"
HANDLER_PATH = f"{NODE}/handlers/handler_x.py"
MODEL_PATH = f"{NODE}/models/model_x.py"
NAMED = (
    "handler:\n  module: omnimarket.nodes.node_x.handlers.handler_x\n"
    "  class: HandlerX\n"
)
READ = (
    "yaml.safe_load(files('omnimarket.nodes.node_x').joinpath('contract.yaml')"
    ".read_text())['config']['limit']"
)
BASE_HANDLER = (
    "class HandlerX:\n    def handle(self, request):\n        return request\n"
)
HELPER = (
    "from importlib.resources import files\n\nimport yaml\n\n\n"
    f"def read():\n    return {READ}\n"
)
PLANTS = {
    "node helper": f"{NODE}/config_reader.py",
    "shared loader": "src/omnimarket/handlers/limit_reader.py",
    "composition root": f"{NODE}/container/container_x.py",
}


def _contract(kind: str) -> str:
    return f"name: node_x\nnode_type: {kind}\n{NAMED}config:\n  limit: 3\n"


def _refusals(files: dict[str, str], kind: str) -> list[str]:
    changes = [
        {
            "path": path,
            "head_text": text,
            "base_text": BASE_HANDLER if path == HANDLER_PATH else None,
            "contract_text": _contract(kind),
            "base_contract_text": _contract(kind),
        }
        for path, text in files.items()
    ]
    result = HandlerCanonicalArchitectureCheckCompute().handle(
        ModelCanonicalArchitectureCheckRequest.model_validate(
            {"changes": changes, "policy": POLICY, "modules": {}, "commits": []}
        )
    )
    return [finding.message for finding in result.findings]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _put(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


def _four_checks(root: Path, files: dict[str, str], kind: str) -> list[str]:
    """Run the four checks on the change and return every refusal."""
    _git(root, "init", "-q", "-b", "dev")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    _put(root, f"{NODE}/__init__.py", "")
    _put(root, f"{NODE}/handlers/__init__.py", "")
    _put(root, HANDLER_PATH, BASE_HANDLER)
    _put(root, f"{NODE}/contract.yaml", _contract(kind))
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    base = _git(root, "rev-parse", "HEAD")
    for path, text in files.items():
        _put(root, path, text)
    _git(root, "add", "-A")

    refused = _refusals(files, kind)
    injection = ValidatorHandlerDi(root=root, baseline={}).validate(
        [root / path for path in files]
    )
    refused += [issue.message for issue in injection.issues]
    shape = ShapeBreaks(root, load_policy()).scan()
    refused += [finding.message for found in shape.found.values() for finding in found]
    refused += shape.errors
    if file_shape.main(
        ["--repo-root", str(root), "--base", base, "--rules", "file-shape"]
    ):
        refused.append("file shape check refused")
    return refused


def _moved_as_named(refusal: str) -> dict[str, str]:
    """Move the read to the placement the refusal names."""
    if "field of the handler's typed request" in refusal:
        assert f"{NODE}/models/model_<name>.py" in refusal or (
            "src/omnimarket/nodes/node_<name>/models/model_<name>.py" in refusal
        )
        return {
            HANDLER_PATH: (
                "class HandlerX:\n    def handle(self, request):\n"
                "        return request.limit\n"
            ),
            MODEL_PATH: (
                "from pydantic import BaseModel\n\n\n"
                "class ModelX(BaseModel):\n    limit: int = 3\n"
            ),
        }
    # Otherwise the refusal names a handler the contract names: the read moves there.
    return {
        HANDLER_PATH: (
            "from importlib.resources import files\n\nimport yaml\n\n\n"
            "class HandlerX:\n    def handle(self, request):\n"
            f"        return {READ}\n"
        )
    }


@pytest.mark.parametrize("plant", sorted(PLANTS))
@pytest.mark.parametrize("kind", ["compute", "effect", "orchestrator", "reducer"])
def test_the_named_placement_passes_all_four_checks(
    tmp_path: Path, plant: str, kind: str
) -> None:
    source = HELPER
    if plant == "composition root":
        source = HELPER.replace("def read():", "def build(registry):").replace(
            "return ", "registry.register_instance(int, "
        )
        source = source.rstrip("\n") + ")\n"
    refusals = _refusals({PLANTS[plant]: source}, kind)
    assert len(refusals) == 1
    # One placement: the shared-handler alternative is not offered for a read.
    assert "Or use" not in refusals[0]

    assert _four_checks(tmp_path, _moved_as_named(refusals[0]), kind) == []


@pytest.mark.parametrize(
    "source",
    [
        "from omnimarket.x import load_contract\n\n\ndef read():\n    return load_contract()\n",
        "from pathlib import Path\n\nSOURCE = Path('contract.yaml')\n\n\n"
        "def read():\n    return SOURCE.read_text()\n",
        "def handle_it(root):\n    return (root / 'nodes/node_x/contract.yml').read_text()\n",
    ],
)
def test_each_form_of_contract_read_is_named(source: str) -> None:
    (refusal,) = _refusals({f"{NODE}/reader.py": source}, "compute")
    assert "field of the handler's typed request" in refusal


def test_other_logic_is_not_called_a_contract_read() -> None:
    source = 'def pick(rows):\n    """Order rows as contract.yaml says."""\n    return sorted(rows)\n'
    (refusal,) = _refusals({f"{NODE}/reader.py": source}, "compute")
    assert "typed request" not in refusal
