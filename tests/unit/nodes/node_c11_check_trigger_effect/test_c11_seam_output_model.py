# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The C11 trigger's contract names the command it publishes as its output model (OMN-26963).

The seam field gate (OMN-24121) resolves the producer's message model from the contract's output_model. The tick
publishes ``ModelC11CheckCommand`` on the topic, so the contract must name it, not the tick's local result; the
command is then the consumer's own request shape. Exemplar: test_c11_topic_has_declared_consumer.py (same directory).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from omnibase_infra.models.model_c11_negative_paths_request import (
    ModelC11NegativePathsRequest,
)
from pydantic import ValidationError

import omnimarket.nodes.node_c11_check_trigger_effect as node_pkg
from omnimarket.nodes.node_c11_check_trigger_effect.models.model_c11_check_trigger import (
    ModelC11CheckCommand,
)
from omnimarket.nodes.node_seam_field_diff_check_effect.handlers import pair_loader

_TOPIC = "onex.cmd.platform.c11-negative-paths-check.v1"


def _contract() -> dict[str, object]:
    path = Path(node_pkg.__file__).parent / "contract.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_c11_producer_model_is_the_command() -> None:
    resolved = pair_loader._producer_model(_contract(), _TOPIC, {})
    assert resolved is not None
    ref, _rule = resolved
    assert ref == (ModelC11CheckCommand.__module__, "ModelC11CheckCommand")


def test_c11_command_validates_as_the_consumer_request() -> None:
    command = ModelC11CheckCommand(
        base_url="http://x",
        credential_ref="K",
        other_tenant_slug="o",
        request_timeout_seconds=3.0,
        timeout_seconds=12.0,
    )
    request = ModelC11NegativePathsRequest.model_validate(command.model_dump())
    assert request.timeout_seconds == 12.0


def test_positive_control_result_model_is_not_the_consumer_request() -> None:
    from omnimarket.nodes.node_c11_check_trigger_effect.models.model_c11_check_trigger import (
        ModelC11CheckTriggerResult,
    )

    with pytest.raises(ValidationError, match="extra_forbidden"):
        ModelC11NegativePathsRequest.model_validate(
            ModelC11CheckTriggerResult(published=True, topic=_TOPIC).model_dump()
        )
