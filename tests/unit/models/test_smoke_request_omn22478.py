# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The optional smoke_request cell of a node contract (OMN-22478)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_smoke_request import (
    ModelSmokeRequest,
    SmokeRequestError,
    parse_contract_smoke_request,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.cmd.omnimarket.integration-reading-publish-requested.v1"


def cell(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "topic": TOPIC,
        "tenant_role": "smoke",
        "payload_shape": {"as_of": "datetime", "readings": "list"},
        "service_principal_ref": "settings:smoke/service-principal",
    }
    return {**base, **fields}


def test_absent_cell_is_none() -> None:
    assert parse_contract_smoke_request({"name": "node_x"}) is None


def test_valid_cell_parses() -> None:
    parsed = parse_contract_smoke_request({"smoke_request": cell()})
    assert isinstance(parsed, ModelSmokeRequest)
    assert parsed.topic == TOPIC


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("topic", "not-a-topic"),
        ("tenant_role", ""),
        ("payload_shape", {}),
        ("service_principal_ref", "hunter2"),
        ("service_principal_ref", "settings:"),
    ],
)
def test_bad_cell_names_its_field(field: str, value: Any) -> None:
    with pytest.raises(SmokeRequestError) as raised:
        parse_contract_smoke_request({"smoke_request": cell(**{field: value})})
    assert field in str(raised.value)


def test_a_value_is_refused_as_not_a_reference() -> None:
    with pytest.raises(SmokeRequestError, match="reference"):
        parse_contract_smoke_request(
            {"smoke_request": cell(service_principal_ref="hunter2")}
        )


def test_extra_key_is_refused() -> None:
    with pytest.raises(SmokeRequestError):
        parse_contract_smoke_request({"smoke_request": cell(password="x")})


def test_publish_effect_contract_declares_its_command_topic() -> None:
    path = (
        Path(__file__).parents[3]
        / "src/omnimarket/nodes/node_integration_reading_publish_effect/contract.yaml"
    )
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    parsed = parse_contract_smoke_request(contract)
    assert parsed is not None
    assert parsed.topic == contract["runtime_dispatch"]["command_topic"]
