# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the frame command's declared models and handler without a bus."""

from __future__ import annotations

import importlib
import json

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_node_frame_compute.container.container_frame_layout import (
    FRAME_LAYOUT,
)
from omnimarket.nodes.node_node_frame_compute.container.container_frame_profile import (
    PROFILE,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeResult,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelNodeFrameLayoutRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_profile import (
    ModelNodeFrameProfileRequest,
)
from tests.nodes.node_node_frame_compute.join_support import join_request
from tests.nodes.node_node_frame_compute.layout_support import (
    DATA,
    REPO,
    digest_of,
    kept_request,
    kept_target,
)

pytestmark = pytest.mark.unit
_CONTRACT = REPO / "src/omnimarket/nodes/node_node_frame_compute/contract.yaml"
_PLAIN = json.loads((DATA / "plain_requests.json").read_bytes())
_BASELINE = json.loads((DATA / "plain_baseline.json").read_bytes())
# The complete result of the in-process layout operation before it had a command.
_KEPT_DIGEST = "a284b8f4ffead83bb05ed49253815c29f6c6b521354636956c7cac225e9d28cd"


def _dispatch(raw: bytes) -> ModelNodeFrameComputeResult:
    contract = yaml.safe_load(_CONTRACT.read_bytes())
    (route,) = contract["handler_routing"]["handlers"]
    # The CLI builds the initial command, then the receiver validates its JSON.
    spec = contract["input_model"]
    assert route["input_model"] == f"{spec['module']}.{spec['name']}"
    model = getattr(importlib.import_module(spec["module"]), spec["name"])
    command = model(**json.loads(raw))
    event = route["event_model"]
    receiver = getattr(importlib.import_module(event["module"]), event["name"])
    assert receiver is model
    request = receiver(**json.loads(command.model_dump_json()))
    binding = route["handler"]
    handler = getattr(importlib.import_module(binding["module"]), binding["name"])()
    result = getattr(handler, route["operation"])(request)
    module, _, name = route["output_model"].rpartition(".")
    assert getattr(importlib.import_module(module), name) is ModelNodeFrameComputeResult
    assert isinstance(result, ModelNodeFrameComputeResult)
    return result


def test_frame_command_request_rebuilds_kept_layout_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = (DATA / "kept_request.json").read_bytes()
    request = ModelNodeFrameLayoutRequest.model_validate_json(raw)
    layout = FRAME_LAYOUT.handle
    target = kept_target()
    assert len(target) == 7
    calls: list[ModelNodeFrameLayoutRequest] = []

    def counted(payload: ModelNodeFrameLayoutRequest) -> ModelNodeFrameComputeResult:
        calls.append(payload)
        return layout(payload)

    monkeypatch.setattr(FRAME_LAYOUT, "handle", counted)
    dumps = []
    for _ in range(2):
        calls.clear()
        result = _dispatch(raw)
        assert calls == [request]
        assert result.refusals == ()
        dumps.append(result.model_dump_json())
        assert [file.relative_path for file in result.files] == sorted(target)
        for file in result.files:
            assert file.content.encode() == target[file.relative_path].encode()
    assert dumps[0] == dumps[1]
    assert digest_of(dumps[0]) == _KEPT_DIGEST


def test_frame_command_request_calls_bound_profile_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = (DATA / "local_compute_v1.json").read_bytes()
    profile = PROFILE.handle
    calls: list[ModelNodeFrameProfileRequest] = []

    def counted(payload: ModelNodeFrameProfileRequest) -> ModelNodeFrameComputeResult:
        calls.append(payload)
        return profile(payload)

    monkeypatch.setattr(PROFILE, "handle", counted)
    result = _dispatch(raw)
    assert calls == [ModelNodeFrameProfileRequest.model_validate_json(raw)]
    assert result.refusals == ()
    assert result.registration is not None


@pytest.mark.parametrize("name", sorted(_PLAIN))
def test_layout_option_gives_the_tree_preserves_plain_bytes(name: str) -> None:
    result = _dispatch(json.dumps(_PLAIN[name]).encode())
    assert digest_of(result.model_dump_json()) == _BASELINE[name]["digest"]


def test_frame_command_request_rejects_join_and_mixed_shapes() -> None:
    declared = kept_request()
    plain = declared["frame"]
    for invalid in (join_request(), {**declared, **plain}, {**plain, "layout": {}}):
        with pytest.raises(ValidationError):
            _dispatch(json.dumps(invalid).encode())
