# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An in-process ``onex delegate`` runs a harness pin through the harness handler in its own process (OMN-27099).

Measured on the operator's Mac (2026-12-16T02:45Z): ``onex delegate --backend-id harness-claude-haiku --bus inmemory
--locus in-process`` ended ``provider_error: No delegation backend 'harness-claude-haiku' with a populated
endpoint_url``, because the in-process port sent the pin down the generic inference path and an in-memory bus has no
harness handler consuming the harness command. The in-process port now hands a ``kind: harness`` pin to the harness
handler directly, so the harness runs on this machine with its own credentials (RULING 2026-12-16T01:53:28Z); every
other call takes the in-process path unchanged. Exemplar:
tests/unit/delegation/test_harness_pin_on_injected_port_omn19998.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_harness_backend_call import (
    ModelHarnessBackendCallRequest,
    ModelHarnessBackendCallResult,
)
from tests.unit.delegation.harness_support_omn26219 import load_overlay
from tests.unit.delegation.test_harness_execute_producer_omn26220 import (
    HARNESS_BACKEND,
    LAB_BACKEND,
    accepted,
)

pytestmark = pytest.mark.unit


class InProcessHarness:
    """The harness handler, injected: records each request and answers as the accepted fixture."""

    def __init__(self) -> None:
        self.requests: list[ModelHarnessBackendCallRequest] = []

    async def handle(
        self, request: ModelHarnessBackendCallRequest
    ) -> ModelHarnessBackendCallResult:
        self.requests.append(request)
        return accepted(request)


def _port(tmp_path: Path, harness: InProcessHarness) -> LocalDelegationDispatchPort:
    return LocalDelegationDispatchPort(
        evidence_db_path=tmp_path / "evidence.sqlite",
        harness_overlay=load_overlay(),
        harness_handler=harness,
    )


def _call(port: LocalDelegationDispatchPort, backend_id: str) -> Any:
    return port.dispatch(
        prompt="Summarize the facts.",
        task_type="document",
        correlation_id=uuid4(),
        max_tokens=16,
        source_file_path=None,
        source_session_id=None,
        wait=True,
        execution_timeout_seconds=30,
        terminal_delivery_margin_seconds=5,
        quality_contract_mode="add",
        acceptance_criteria=(),
        tenant_id=None,
        backend_id=backend_id,
        attribution={"caller_lane": "claudetokens-0425b"},
    )


async def test_a_harness_pin_runs_through_the_harness_handler_in_process(
    tmp_path: Path,
) -> None:
    harness = InProcessHarness()
    got = await _call(_port(tmp_path, harness), HARNESS_BACKEND)
    assert [r.pinned_backend_id for r in harness.requests] == [HARNESS_BACKEND]
    assert harness.requests[0].caller_lane == "claudetokens-0425b"
    assert harness.requests[0].timeout_seconds == 30.0
    assert got["status"] == "completed"
    assert got["content"] == "the harness answer"
    assert got["provider"] == HARNESS_BACKEND


async def test_a_pin_the_overlay_does_not_declare_harness_never_reaches_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = InProcessHarness()
    port = _port(tmp_path, harness)
    seen: list[str | None] = []

    async def generic(**kwargs: Any) -> dict[str, object]:
        seen.append(kwargs.get("backend_id"))
        return {"status": "completed", "content": "generic path"}

    monkeypatch.setattr(port, "_dispatch_rungs_naming_skips", generic)
    got = await _call(port, LAB_BACKEND)
    assert harness.requests == []
    assert seen == [LAB_BACKEND]
    assert got["content"] == "generic path"
