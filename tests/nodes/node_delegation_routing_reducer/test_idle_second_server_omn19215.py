# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19215 AC6: an idle second server takes the next run while the first is busy.

A backend placed as a ``fallback`` was chosen by order only, so the load the
decision read never bore on it: it read idle while every run queued on the rung
it mirrors. It now takes a first choice when that rung has runs in flight and it
reads idle. With the rung idle, or with no reading, the rung keeps the run.
"""

from __future__ import annotations

import textwrap
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_DNS, uuid5

import pytest

from omnimarket.models.delegation.model_endpoint_load import ModelEndpointLoad
from omnimarket.models.delegation.model_endpoint_load_snapshot import (
    ModelEndpointLoadSnapshot,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)

pytestmark = pytest.mark.unit

_RUNG = "local-coder"
_SECOND = "local-second-server"

_TIERS_YAML = textwrap.dedent(
    """\
    tiers:
      - name: local
        cost_per_1k_tokens: 0.0
        models:
          - id: model-a
            backend_id: local-coder
            max_context_tokens: 65536
            use_for: [code_generation]
            fast_path_threshold_tokens: 65536
        eval_before_accept: false
        max_retries: 0
    """
)

_BIFROST_YAML = textwrap.dedent(
    """\
    config_version: "1.0.0"
    schema_version: "bifrost_delegation.v1"
    backends:
      - backend_id: local-coder
        provider: local
        endpoint_url: "http://198.51.100.10:8000/v1/chat/completions"
        model_name: model-a
        tier: local
        capabilities: [code_generation]
      - backend_id: local-second-server
        provider: local
        endpoint_url: "http://198.51.100.20:8000/v1/chat/completions"
        model_name: model-a-quantized
        tier: local
        capabilities: [code_generation]
        placement:
          tier: local
          fallback_for: [local-coder]
          max_context_tokens: 4096
    routing_rules:
      - rule_id: "7770b87c-9dc5-508d-9ee7-d7ac15acdfeb"
        priority: 10
        task_class: code_generation
        task_class_contract_version: "1.0.0"
        backend_policy_version: "1.0.0"
        match_operation_types: [chat_completion]
        match_capabilities: [code_generation]
        backend_ids: [local-coder]
        fallback_policy:
          action: escalate_to_next_tier
          max_retries: 1
          on_exhaust: return_error
        shadow_policy_id: "9f0bcb8c-c33e-5016-a33a-f41a54b04c2b"
    default_backends:
      - local-coder
    """
)

_TASK_CLASS_CONTRACT_YAML = textwrap.dedent(
    """\
    task_classes:
      code_generation:
        gateway_exposure: public
        cloud_routing_policy: allowed
        pricing_ceiling_per_1k_tokens: 1.0
        definition_of_done:
          deterministic:
            - response_non_empty
        escalation_policy:
          max_escalations: 1
          tier_order:
            - local
    """
)


def _reset() -> None:
    routing._config = None
    routing._config_spread_peers = None
    routing._get_task_class_contract.cache_clear()
    routing._load_bifrost_endpoints.cache_clear()


@pytest.fixture(autouse=True)
def _bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    for key, name, text in (
        ("DELEGATION_ROUTING_TIERS_PATH", "routing_tiers.yaml", _TIERS_YAML),
        ("BIFROST_CONTRACT_PATH", "bifrost.yaml", _BIFROST_YAML),
        ("TASK_CLASS_CONTRACT_PATH", "task_classes.yaml", _TASK_CLASS_CONTRACT_YAML),
    ):
        (tmp_path / name).write_text(text)
        monkeypatch.setenv(key, str(tmp_path / name))
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(tmp_path / "no-overlay.yaml"))
    _reset()
    yield
    _reset()


def _load(
    rung: tuple[int, int], second: tuple[int, int] | None
) -> ModelEndpointLoadSnapshot:
    """``(waiting, running)`` of each server; ``None`` for an unreadable second one."""
    return ModelEndpointLoadSnapshot(
        as_of=datetime.now(UTC),
        loads=(
            ModelEndpointLoad(backend_ref=_RUNG, waiting=rung[0], running=rung[1]),
            ModelEndpointLoad(backend_ref=_SECOND, reason="no counter")
            if second is None
            else ModelEndpointLoad(
                backend_ref=_SECOND, waiting=second[0], running=second[1]
            ),
        ),
    )


def _request(prompt: str = "Write a function.") -> ModelDelegationRequest:
    return ModelDelegationRequest(
        prompt=prompt,
        task_type="code_generation",
        correlation_id=uuid5(NAMESPACE_DNS, "omn-19215-idle-second"),
        emitted_at=datetime.now(UTC),
    )


@pytest.mark.parametrize("rung", [(0, 1), (1, 1), (0, 2)])
def test_an_idle_second_server_takes_the_run_while_the_rung_is_busy(
    rung: tuple[int, int],
) -> None:
    decision = routing.delta(_request(), load_state=_load(rung, (0, 0)))
    assert decision.selected_backend_ref == _SECOND
    assert "Load-aware" in decision.rationale


@pytest.mark.parametrize(
    ("rung", "second"),
    [
        ((0, 0), (0, 0)),
        ((0, 1), (0, 1)),
        ((0, 1), (1, 0)),
        ((0, 1), None),
    ],
)
def test_the_rung_keeps_the_run_otherwise(
    rung: tuple[int, int], second: tuple[int, int] | None
) -> None:
    decision = routing.delta(_request(), load_state=_load(rung, second))
    assert decision.selected_backend_ref == _RUNG


def test_with_no_load_reading_the_rung_keeps_the_run() -> None:
    assert routing.delta(_request()).selected_backend_ref == _RUNG


def test_a_prompt_over_the_second_server_window_stays_on_the_rung() -> None:
    decision = routing.delta(_request("word " * 3000), load_state=_load((0, 1), (0, 0)))
    assert decision.selected_backend_ref == _RUNG
