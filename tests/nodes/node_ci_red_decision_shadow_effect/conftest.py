# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared fixtures: a bound settings record, a recorded request and a stub serving unit."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.models.ci_red_shadow import ModelCiRedShadowRequest
from omnimarket.nodes.node_ci_red_decision_shadow_effect import (
    HandlerCiRedDecisionShadow,
)

NODE = "node_ci_red_decision_shadow_effect"
ADAPTER_SHA = "a" * 64
ENDPOINT = "http://127.0.0.1:8765/predict"
PROBABILITIES = {"shared_cause": 0.07, "flaky_or_base": 0.9, "real_failure": 0.03}


def overlay_document(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "endpoint_url": ENDPOINT,
        "adapter_path": str(tmp_path / "adapter"),
        "adapter_sha": ADAPTER_SHA,
        "threshold": 0.8,
        "request_timeout_s": 5,
    }
    document.update(changes)
    return document


class StubStore:
    """A settings store holding ``document`` for the node (``None``: holding no record)."""

    def __init__(self, document: Any, error: Exception | None = None) -> None:
        self.document = document
        self.error = error

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        assert overlay_id == NODE
        if self.error is not None:
            raise self.error
        return None if self.document is None else {"document": self.document}


def request_model(**changes: Any) -> ModelCiRedShadowRequest:
    fields: dict[str, Any] = {
        "repo": "example-repo",
        "pr": 7,
        "head_sha": "f" * 40,
        "check_name": "Tests (Split 1/20)",
        "job_id": 101,
        "run_attempt": 1,
        "base": "dev",
        "workflow": "CI",
        "conclusion": "failure",
        "failed_steps": ("Run tests",),
        "error_lines": ("E   AssertionError",),
        "log_tail": "1 failed",
        "observed_at": "2026-12-05T12:00:00Z",
    }
    fields.update(changes)
    return ModelCiRedShadowRequest.model_validate(fields)


class StubUnit:
    """A serving unit that records each request and answers with ``respond``."""

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.seen: list[dict[str, Any]] = []
        self._respond = respond
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(json.loads(request.content))
        return self._respond(request)


def answering(
    probabilities: dict[str, float] | None = None, adapter_sha: str = ADAPTER_SHA
) -> StubUnit:
    body = {
        "adapter_sha": adapter_sha,
        "probabilities": probabilities or PROBABILITIES,
    }
    return StubUnit(lambda _request: httpx.Response(200, json=body))


def handler_for(
    transport: httpx.BaseTransport, store: StubStore
) -> HandlerCiRedDecisionShadow:
    handler = HandlerCiRedDecisionShadow()
    handler.transport = transport
    handler.environ = {}
    handler.store = cast("ProtocolOverlayStore", store)
    return handler


@pytest.fixture
def store(tmp_path: Path) -> StubStore:
    return StubStore(overlay_document(tmp_path))
