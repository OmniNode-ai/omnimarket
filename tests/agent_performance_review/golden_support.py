# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Disposable native SQLite and guarded form for APR golden chains."""

from __future__ import annotations

import http.client
import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from omnimarket.models.agent_performance_review.enum_agent_performance_review_category import (
    EnumAgentPerformanceReviewCategory,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewFinishRequest,
    ModelAgentPerformanceReviewStartRequest,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    build_finish,
    build_start,
    initialize,
    load_settings,
    stop,
)


@dataclass
class GoldenChain:
    settings_path: Path

    def start_request(self) -> ModelAgentPerformanceReviewStartRequest:
        return ModelAgentPerformanceReviewStartRequest(
            request_id="golden-task",
            title="Edit the report",
            goal="Clarify the result",
            success_criteria=("Use plain language",),
            category=EnumAgentPerformanceReviewCategory.WRITING,
            baseline_source="user-stated",
        )

    def start(self):
        return build_start(settings_path=self.settings_path).handle(
            self.start_request()
        )

    def finish(self, task_id: str, result: str = "Edited the report"):
        return build_finish(settings_path=self.settings_path).handle(
            ModelAgentPerformanceReviewFinishRequest(
                task_id=task_id, event_id="golden-finish", result=result
            )
        )

    def http(self, url: str, suffix: str = "", payload: dict | None = None):
        parts = urlsplit(url)
        assert parts.scheme == "http"
        assert parts.hostname == "127.0.0.1"
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
        headers = {}
        body = None
        if payload is not None:
            body = json.dumps(payload)
            headers = {
                "Content-Type": "application/json",
                "Origin": f"http://{parts.netloc}",
            }
        try:
            conn.request(
                "POST" if payload is not None else "GET",
                parts.path + suffix,
                body,
                headers,
            )
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()


@pytest.fixture
def apr_chain(tmp_path: Path):
    path = tmp_path / "config" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    try:
        yield GoldenChain(path)
    finally:
        stop(load_settings(path))
