# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real start-orchestrator -> native SQLite -> guarded form golden chain."""

import json

import pytest

from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    build_start,
)
from omnimarket.nodes.node_agent_performance_review_start_orchestrator.handlers.handler_start_task import (
    HandlerAgentPerformanceReviewStartTask,
)
from tests.agent_performance_review.golden_support import apr_chain as apr_chain

pytestmark = pytest.mark.unit


def test_start_records_task_and_exposes_the_same_live_card(apr_chain):
    handler = build_start(settings_path=apr_chain.settings_path)
    assert isinstance(handler, HandlerAgentPerformanceReviewStartTask)
    request = apr_chain.start_request()
    first = handler.handle(request)
    assert handler.handle(request) == first
    assert first.revision == 1
    status, body = apr_chain.http(first.review_url, "api/card")
    assert status == 200
    card = json.loads(body)
    assert card["title"] == request.title
    assert card["goal"] == request.goal
    assert card["status"] == "in_progress"
    assert card["review"] is None
