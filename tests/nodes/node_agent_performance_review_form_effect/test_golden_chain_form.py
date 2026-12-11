# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Native form effect: in-process HTTP -> SQLite -> persisted review."""

import json

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_agent_performance_review_form_effect.cli import (
    performance_review_group,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.handlers.handler_form_host import (
    HandlerAgentPerformanceReviewFormHost,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    _providers,
    build_start,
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


def test_cli_exports_saved_and_skipped_reviews(apr_chain):
    first = apr_chain.start()
    saved = apr_chain.finish(first.task_id)
    second = build_start(settings_path=apr_chain.settings_path).handle(
        apr_chain.start_request().model_copy(update={"request_id": "golden-skip"})
    )
    skipped = apr_chain.finish(second.task_id)

    for task in (saved, skipped, skipped):
        status, _ = apr_chain.http(task.review_url, "api/submit", {"skip": True})
        assert status == 200

    status, reopened = apr_chain.http(saved.review_url, "api/card")
    assert status == 200
    card = json.loads(reopened)
    assert card["review"] is None
    ratings = {"run_overall": 5, "quality": 4, "speed": 3, "resource_efficiency": 2}
    status, _ = apr_chain.http(
        saved.review_url,
        "api/submit",
        {"goal_met": "yes", "ratings": ratings, "revision": card["revision"]},
    )
    assert status == 200

    export = CliRunner().invoke(
        performance_review_group, ["--settings", str(apr_chain.settings_path), "export"]
    )
    assert export.exit_code == 0, export.output
    lines = [json.loads(line) for line in export.stdout.splitlines()]
    assert len(lines) == 2
    reviews = {line["task_id"]: line for line in lines}
    assert reviews[saved.task_id]["review"]["ratings"] == ratings
    assert reviews[saved.task_id]["skip_count"] == 1
    assert reviews[skipped.task_id]["review"] is None
    assert reviews[skipped.task_id]["skip_count"] == 2
