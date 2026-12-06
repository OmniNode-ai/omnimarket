# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Native form effect: actual guarded HTTP -> SQLite -> persisted review."""

import json

import pytest

from omnimarket.nodes.node_agent_performance_review_form_effect.handlers.handler_form_host import (
    HandlerAgentPerformanceReviewFormHost,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    _providers,
)
from omnimarket.protocols.protocol_agent_performance_review_form_host import (
    ProtocolAgentPerformanceReviewFormHost,
)
from tests.agent_performance_review.golden_support import apr_chain as apr_chain

pytestmark = pytest.mark.unit


def test_form_saves_four_human_ratings_and_reopens_read_only(apr_chain):
    providers = _providers(apr_chain.settings_path, None)
    assert isinstance(
        providers[ProtocolAgentPerformanceReviewFormHost],
        HandlerAgentPerformanceReviewFormHost,
    )
    started = apr_chain.start()
    finished = apr_chain.finish(started.task_id)
    status, page = apr_chain.http(finished.review_url)
    assert status == 200
    assert b"<!doctype html>" in page.lower()
    status, body = apr_chain.http(finished.review_url, "api/card")
    assert status == 200
    revision = json.loads(body)["revision"]
    ratings = {"run_overall": 5, "quality": 4, "speed": 3, "resource_efficiency": 2}
    submission = {
        "goal_met": "yes",
        "failure_reasons": [],
        "ratings": ratings,
        "revision": revision,
    }
    status, body = apr_chain.http(finished.review_url, "api/submit", submission)
    assert status == 200
    assert json.loads(body)["status"] == "saved"
    status, body = apr_chain.http(finished.review_url, "api/card")
    assert status == 200
    card = json.loads(body)
    assert card["status"] == "reviewed"
    assert card["review"]["ratings"] == ratings
    status, _ = apr_chain.http(
        finished.review_url,
        "api/submit",
        {**submission, "ratings": {**ratings, "quality": 1}},
    )
    assert status == 409
