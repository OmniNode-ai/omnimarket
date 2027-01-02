# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the versioned profile, including duties left with the caller."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_node_frame_compute.container.container_frame_profile import (
    PROFILE,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_profile import (
    ModelNodeFrameCommandRequest,
    ModelNodeFrameProfileRequest,
)
from tests.nodes.node_node_frame_compute.layout_support import DATA
from tests.nodes.node_node_frame_compute.test_emitted_package import _ROOT, _write

pytestmark = pytest.mark.unit


def _case() -> dict[str, Any]:
    return dict(json.loads((DATA / "local_compute_v1.json").read_text()))


@pytest.mark.parametrize(
    "override",
    [
        {"profile": "local-compute-v2"},
        {"layout": {}},
        {"adapter_reference": "omnimarket.nodes:Plugin.attr"},
        {"adapter_reference": "omnimarket.class:Plugin"},
        {"adapter_reference": "omnimarket.nodes:import"},
        {"body_digests": []},
        {"description": " "},
        {"pack": "\t"},
        {"caller": ""},
        {"extra": False},
    ],
)
def test_unknown_or_incomplete_options_cannot_fall_back_to_plain(
    override: dict[str, object],
) -> None:
    data = _case()
    data["layout"].update(override)
    with pytest.raises(ValidationError):
        ModelNodeFrameCommandRequest.model_validate_json(json.dumps(data))


@pytest.mark.parametrize("name", ["PluginBatchDue", "register_batch_due"])
def test_layout_option_gives_the_tree_files_and_registration_entries(name: str) -> None:
    data = _case()
    target = (
        "omnimarket.nodes.node_batch_due_compute.handlers.handler_batch_due_compute:"
        + name
    )
    data["layout"]["adapter_reference"] = target
    request = ModelNodeFrameProfileRequest.model_validate_json(json.dumps(data))
    result = PROFILE.handle(request)
    assert not result.refusals
    assert not result.complete_files
    assert result == PROFILE.handle(request)
    receipt = result.registration
    assert receipt is not None
    assert [(e.group, e.name, e.target) for e in receipt.entries] == [
        (
            "onex.nodes",
            "node_batch_due_compute",
            "omnimarket.nodes.node_batch_due_compute",
        ),
        ("onex.domain_plugins", "batch_due", target),
    ]
    assert "pyproject.toml" in receipt.manual_files
    assert result.handler_path in receipt.manual_files
    assert receipt.caller == data["layout"]["caller"]
    paths = [f.relative_path for f in result.files]
    assert paths == sorted(set(paths))
    assert result.handler_path in paths
    assert any(p.endswith("/contract.yaml") for p in paths)
    assert any(p.endswith("/metadata.yaml") for p in paths)
    assert not any("NotImplementedError" in f.content for f in result.files)


def test_layout_option_gives_the_tree_names_every_manual_file() -> None:
    result = PROFILE.handle(
        ModelNodeFrameProfileRequest.model_validate_json(json.dumps(_case()))
    )
    assert not result.refusals
    receipt = result.registration
    assert receipt is not None
    assert receipt.manual_files == (
        "pyproject.toml",
        "src/omnimarket/nodes/node_batch_due_compute/container/"
        "container_batch_due_compute.py",
        "src/omnimarket/nodes/node_batch_due_compute/handlers/"
        "handler_batch_due_compute.py",
        "tests/nodes/node_batch_due_compute/test_batch_due_compute.py",
    )


def test_body_drift_yields_no_installation_plan() -> None:
    data = _case()
    body = data["bodies"][0]
    body["source"] = body["source"].replace(">=", ">")
    result = PROFILE.handle(
        ModelNodeFrameProfileRequest.model_validate_json(json.dumps(data))
    )
    assert result.refusals
    assert not result.files
    assert not result.complete_files
    assert "registration" not in result.model_dump()


@pytest.mark.parametrize(
    "defect",
    [
        "rename",
        "duplicate",
        "missing",
        "import",
        "second",
        "alias",
        "syntax",
        "package",
        "kind",
    ],
)
def test_invalid_profile_never_returns_partial_files(defect: str) -> None:
    data = _case()
    if defect == "rename":
        data["bodies"][0]["name"] = "other"
    elif defect == "duplicate":
        data["bodies"] *= 2
    elif defect == "missing":
        data["bodies"].clear()
    elif defect == "import":
        data["protocol_source"] = (
            "from foreign import Other\n" + data["protocol_source"]
        )
    elif defect == "second":
        data["protocol_source"] += "\n    def another(self) -> bool: ...\n"
    elif defect == "alias":
        data["protocol_source"] = "import math as m\n" + data["protocol_source"]
    elif defect == "syntax":
        data["protocol_source"] += "invalid source"
    elif defect == "package":
        data["package_root"] = "another.nodes"
    elif defect == "kind":
        data["node_kind"] = "reducer"
    result = PROFILE.handle(
        ModelNodeFrameProfileRequest.model_validate_json(json.dumps(data))
    )
    assert result.refusals
    assert result.files == ()
    assert result.complete_files == ()
    assert result.registration is None


def test_generated_contract_drives_the_stored_decision_in_a_fresh_tree(
    tmp_path: Path,
) -> None:
    request = ModelNodeFrameProfileRequest.model_validate_json(json.dumps(_case()))
    result = PROFILE.handle(request)
    target = {f.relative_path: f.content for f in result.files}
    assert len(target) == 7
    assert request.bodies[0].source in target[result.handler_path]
    _write(tmp_path, target)
    root = tmp_path / _ROOT
    for path, content in target.items():
        assert (root / path).read_bytes() == content.encode()
    contract = yaml.safe_load(
        target["src/omnimarket/nodes/node_batch_due_compute/contract.yaml"]
    )
    (route,) = contract["handler_routing"]["handlers"]
    assert route["operation"] == "batch_due_decide"
    # A clean package root prevents an installed omnimarket from supplying missing files.
    (root / "src/omnimarket/__init__.py").touch()
    program = """
import importlib
import json
import sys
sys.path.insert(0, sys.argv[1])
route = json.loads(sys.argv[2])
module, _, name = route["input_model"].rpartition(".")
request = getattr(importlib.import_module(module), name)
handler = route["handler"]
run = getattr(importlib.import_module(handler["module"]), handler["name"])().handle
module, _, name = route["output_model"].rpartition(".")
result = getattr(importlib.import_module(module), name)
answers = []
for n in (4, 5, 6):
    reply = run(request.model_validate({"facts": {"count": n, "limit": 5}}))
    assert type(reply) is result
    answers.append(reply.is_due.due)
print(json.dumps(answers))
"""
    observed = subprocess.run(
        [sys.executable, "-IB", "-c", program, str(root / "src"), json.dumps(route)],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert observed.stdout.strip() == "[false, true, true]"
