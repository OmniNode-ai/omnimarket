# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27019: the routing reads a store change of ``local_endpoints`` without a runtime restart.

A routing change is a settings-store write (RULING 2026-12-06T16:52:10Z). The store's value reaches the runtime's
settings root as a new ``delegation_routing`` document, but the routing reducer kept its ladder and its cached
endpoints until the process restarted: the binding it compared held the file paths and the paid rungs, never the local
endpoints. Measured on dev 2026-12-07: after the routing document named Qwen4-35B-A3B, runs still answered
Inkling-2-Mini until the next hourly restart.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)

pytestmark = pytest.mark.unit

_GPU = "http://198.51.100.10:8112/v1/chat/completions"
_RUNG = "local-heavy-reasoning"
# OMN-21344: a summarization request is served first by the fast local rung.
_ROUTED = "local-coder"


def _reset() -> None:
    routing._config = None
    routing._config_binding = None
    routing._config_spread_peers = None
    routing._config_spread_weights = None
    routing._get_task_class_contract.cache_clear()
    routing._load_bifrost_endpoints.cache_clear()


def _write(overlay: Path, model: str) -> None:
    rows: list[dict[str, Any]] = [
        {
            "backend_id": backend_id,
            "provider": "local",
            "tier": "local",
            "endpoint_url": _GPU,
            "model_name": model,
        }
        for backend_id in ("local-coder", _RUNG)
    ]
    overlay.write_text(
        yaml.safe_dump(
            {
                "schema_version": "delegation_routing_overlay.v1",
                "local_endpoints": {"backends": rows},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def overlay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Generator[Path, None, None]:
    path = tmp_path / "routing_overlay.yaml"
    _write(path, "Inkling-2-Mini")
    monkeypatch.setenv("DELEGATION_ROUTING_OVERLAY_PATH", str(path))
    # The overlay root resolver adds the store root under HOME and the overlay home clone beside the registry root
    # (OMNIBASE_PATH, OMNI_HOME); on a machine where either holds the house delegation_routing document, that
    # document wins over DELEGATION_ROUTING_OVERLAY_PATH and the test routes on it. Neither is derived here.
    for name in ("OMNIBASE_PATH", "OMNI_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("BIFROST_CONTRACT_PATH", raising=False)
    monkeypatch.delenv("DELEGATION_ROUTING_TIERS_PATH", raising=False)
    monkeypatch.delenv("TASK_CLASS_CONTRACT_PATH", raising=False)
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(tmp_path / "no_bifrost.yaml"))
    monkeypatch.setattr(routing, "_backend_secret_available", lambda _backend: True)
    _reset()
    yield path
    _reset()


def _request() -> ModelDelegationRequest:
    return ModelDelegationRequest(
        prompt="Summarize: the build passed.",
        task_type="summarization",
        correlation_id=uuid4(),
        emitted_at=datetime.now(UTC),
    )


def test_a_store_change_of_local_endpoints_routes_without_a_restart(
    overlay: Path,
) -> None:
    before = routing.delta(_request())
    assert before.selected_backend_ref == _ROUTED
    assert before.selected_model == "Inkling-2-Mini"

    # The settings root takes the store's new value; nothing restarts and no cache is cleared by hand.
    _write(overlay, "Qwen4-35B-A3B")

    after = routing.delta(_request())
    assert after.selected_backend_ref == _ROUTED
    assert after.selected_model == "Qwen4-35B-A3B"


def test_an_unchanged_document_keeps_the_loaded_ladder(overlay: Path) -> None:
    routing.delta(_request())
    first = routing._get_config()
    assert routing._get_config() is first
