# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every kept request without a layout gives what it gave before (OMN-28771)."""

from __future__ import annotations

import json
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_compute import (
    HandlerNodeFrameCompute,
)
from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_layout import (
    HandlerNodeFrameLayout,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelNodeFrameLayoutRequest,
)
from tests.nodes.node_node_frame_compute.layout_support import (
    DATA,
    REPO,
    digest_of,
    kept_request,
)

_REQUESTS: dict[str, Any] = json.loads(
    (DATA / "plain_requests.json").read_text("utf-8")
)
_BASELINE: dict[str, Any] = json.loads(
    (DATA / "plain_baseline.json").read_text("utf-8")
)


def test_without_layout_unchanged_reads_every_kept_request() -> None:
    assert len(_REQUESTS) == 9
    assert sorted(_REQUESTS) == sorted(_BASELINE)


@pytest.mark.parametrize("name", sorted(_REQUESTS))
def test_without_layout_unchanged_files_dump_and_digest(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def taken_the_new_way(self: object, request: object) -> None:
        raise AssertionError("a request without a layout took the layout operation")

    monkeypatch.setattr(HandlerNodeFrameLayout, "handle", taken_the_new_way)
    request = ModelNodeFrameComputeRequest.model_validate_json(
        json.dumps(_REQUESTS[name])
    )

    result = HandlerNodeFrameCompute().handle(request)

    assert {
        "files": {f.relative_path: digest_of(f.content) for f in result.files},
        "complete_files": {
            f.relative_path: digest_of(f.content) for f in result.complete_files
        },
        "refusals": [r.reason for r in result.refusals],
        "digest": digest_of(result.model_dump_json()),
    } == _BASELINE[name]


def test_without_layout_unchanged_route_stays_with_the_old_handler() -> None:
    contract = yaml.safe_load(
        (REPO / "src/omnimarket/nodes/node_node_frame_compute/contract.yaml").read_text(
            "utf-8"
        )
    )
    routes = contract["handler_routing"]["handlers"]
    assert [route["handler"]["name"] for route in routes] == ["HandlerNodeFrameCompute"]

    with pytest.raises(ValidationError):
        ModelNodeFrameComputeRequest.model_validate_json(json.dumps(kept_request()))
    for request in _REQUESTS.values():
        with pytest.raises(ValidationError):
            ModelNodeFrameLayoutRequest.model_validate_json(json.dumps(request))
