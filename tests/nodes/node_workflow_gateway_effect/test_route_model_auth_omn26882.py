# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every gateway route declares its auth, as the strict runtime route model requires (OMN-26882).

omnibase_infra's ModelHttpIngressRoute refuses a route that declares neither ``auth`` nor
``authorization``, so a gateway contract with undeclared auth serves no ingress route.

Exemplar: src/omnimarket/nodes/node_inference_credentials/contract.yaml (``authorization: tenant``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_workflow_gateway_effect.handlers.http_dependencies import (
    load_routes,
)

CONTRACT = Path(__file__).resolve().parents[3] / (
    "src/omnimarket/nodes/node_workflow_gateway_effect/contract.yaml"
)
AUTH_WORDS = {"tenant", "anonymous"}
OPERATIONS = ["submit", "contracts", "status", "tenant_key_register", "receipt"]


def _routes() -> list[dict[str, Any]]:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["http_routes"]


def test_gateway_declares_the_five_routes() -> None:
    assert [r["operation"] for r in _routes()] == OPERATIONS


@pytest.mark.parametrize("operation", OPERATIONS)
def test_route_model_every_gateway_route_declares_its_auth(operation: str) -> None:
    route = next(r for r in _routes() if r["operation"] == operation)
    assert ("authorization" in route) != ("auth" in route)
    assert route.get("authorization", route.get("auth")) in AUTH_WORDS | {
        "tenant_identity"
    }


def test_route_model_every_gateway_route_is_tenant_authenticated() -> None:
    """The mount refuses a caller it cannot resolve to a tenant, so no route is anonymous."""
    assert {r["operation"]: r.get("authorization") for r in _routes()} == dict.fromkeys(
        OPERATIONS, "tenant"
    )


def test_route_model_the_mount_reads_the_declared_auth() -> None:
    assert {
        route.operation: route.authorization for route in load_routes()
    } == dict.fromkeys(OPERATIONS, "tenant")
