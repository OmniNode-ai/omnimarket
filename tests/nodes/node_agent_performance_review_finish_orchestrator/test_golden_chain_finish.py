# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real finish-orchestrator -> persisted task -> guarded form golden chain."""

import json

import pytest

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
)
from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.handlers.handler_finish_task import (
    HandlerAgentPerformanceReviewFinishTask,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    build_finish,
)
from tests.agent_performance_review.golden_support import apr_chain as apr_chain

pytestmark = pytest.mark.unit


def test_finish_retries_once_and_keeps_original_card_on_conflict(apr_chain):
    started = apr_chain.start()
    handler = build_finish(settings_path=apr_chain.settings_path)
    assert isinstance(handler, HandlerAgentPerformanceReviewFinishTask)
    finished = apr_chain.finish(started.task_id)
    assert apr_chain.finish(started.task_id) == finished
    assert finished.review_url == started.review_url
    assert finished.status == "awaiting_review"
    with pytest.raises(AgentPerformanceReviewError) as exc:
        apr_chain.finish(started.task_id, result="A different result")
    assert exc.value.error.code == EnumAgentPerformanceReviewErrorCode.REQUEST_CONFLICT
    status, body = apr_chain.http(finished.review_url, "api/card")
    assert status == 200
    card = json.loads(body)
    assert card["result"] == "Edited the report"
    assert card["status"] == "awaiting_review"
    assert card["review"] is None


def test_runtime_handlers_use_the_configured_installation(apr_chain, monkeypatch):
    from importlib import import_module
    from pathlib import Path

    from omnibase_core.contracts.contract_loader import load_contract

    from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
        ModelAgentPerformanceReviewFinishRequest,
    )

    home = apr_chain.settings_path.parent / "runtime-home"
    settings = home / ".config/omnimarket/apr.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(apr_chain.settings_path.read_bytes())
    settings.chmod(0o600)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("OMNIMARKET_APR_SETTINGS", raising=False)
    nodes = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"

    def runtime_handler(operation):
        contract = load_contract(
            nodes
            / f"node_agent_performance_review_{operation}_orchestrator/contract.yaml"
        )
        entry = contract["handler"]
        return getattr(import_module(entry["module"]), entry["class"])()

    started = runtime_handler("start").handle(apr_chain.start_request())
    finished = runtime_handler("finish").handle(
        ModelAgentPerformanceReviewFinishRequest(
            task_id=started.task_id, event_id="runtime-finish", result="Reviewed"
        )
    )
    assert finished.review_url == started.review_url
    status, body = apr_chain.http(finished.review_url, "api/card")
    assert status == 200
    assert json.loads(body)["result"] == "Reviewed"
