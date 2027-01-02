# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the delivery nodes on the recorded requests."""

import json
from pathlib import Path
from typing import Any

from omnimarket.models.rsd_delivery.model_rsd_delivery_orchestrator_request import (
    ModelRsdDeliveryOrchestratorRequest,
)
from omnimarket.models.rsd_delivery.model_rsd_delivery_orchestrator_result import (
    ModelRsdDeliveryOrchestratorResult,
)
from omnimarket.nodes.node_rsd_delivery_orchestrator import (
    HandlerRsdDeliveryOrchestrator,
)

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "rsd_delivery"


def read(name: str) -> dict[str, Any]:
    return dict(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")))


def load(name: str) -> dict[str, Any]:
    """The request or result of an example, without its note about itself."""
    data = read(name)
    data.pop("provenance", None)
    return data


def provenance(name: str) -> dict[str, str]:
    """What the example says about where its claims come from."""
    return dict(read(name).get("provenance", {}))


def project(data: dict[str, Any]) -> ModelRsdDeliveryOrchestratorResult:
    request = ModelRsdDeliveryOrchestratorRequest.model_validate_json(json.dumps(data))
    return HandlerRsdDeliveryOrchestrator().handle(request)
