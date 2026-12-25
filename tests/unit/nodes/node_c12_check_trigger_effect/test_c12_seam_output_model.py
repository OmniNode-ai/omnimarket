# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The C12 trigger's contract names the command it publishes as its output model (OMN-26963).

The seam field gate (OMN-24121) resolves the producer's message model from the contract's output_model. The tick
publishes ``ModelC12CheckCommand`` on the topic, so the contract must name it, not the tick's local result; the
command is then the consumer's own request shape. Exemplar: test_c12_topic_has_declared_consumer.py (same directory).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from omnibase_infra.models.model_c12_provider_catalogue_request import (
    ModelC12ProviderCatalogueRequest,
)
from pydantic import ValidationError

import omnimarket.nodes.node_c12_check_trigger_effect as node_pkg
from omnimarket.nodes.node_c12_check_trigger_effect.models.model_c12_check_trigger import (
    ModelC12CheckCommand,
)
from omnimarket.nodes.node_seam_field_diff_check_effect.handlers import pair_loader

_TOPIC = "onex.cmd.platform.c12-provider-catalogue-check.v1"


def _contract() -> dict[str, object]:
    path = Path(node_pkg.__file__).parent / "contract.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_c12_producer_model_is_the_command() -> None:
    resolved = pair_loader._producer_model(_contract(), _TOPIC, {})
    assert resolved is not None
    ref, _rule = resolved
    assert ref == (ModelC12CheckCommand.__module__, "ModelC12CheckCommand")


def test_c12_command_validates_as_the_consumer_request() -> None:
    command = ModelC12CheckCommand(
        container="x", observe_timeout_seconds=3.0, timeout_seconds=12.0
    )
    request = ModelC12ProviderCatalogueRequest.model_validate(command.model_dump())
    assert request.timeout_seconds == 12.0


def test_positive_control_result_model_is_not_the_consumer_request() -> None:
    from omnimarket.nodes.node_c12_check_trigger_effect.models.model_c12_check_trigger import (
        ModelC12CheckTriggerResult,
    )

    with pytest.raises(ValidationError, match="extra_forbidden"):
        ModelC12ProviderCatalogueRequest.model_validate(
            ModelC12CheckTriggerResult(published=True, topic=_TOPIC).model_dump()
        )
