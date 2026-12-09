# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Disposable native SQLite and in-process HTTP for APR golden chains."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from omnibase_infra.models.dispatch.model_system_clock import SYSTEM_CLOCK

from omnimarket.models.agent_performance_review.enum_agent_performance_review_category import (
    EnumAgentPerformanceReviewCategory,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
    ModelAgentPerformanceReviewFormRequest,
    ModelAgentPerformanceReviewFormResult,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewFinishRequest,
    ModelAgentPerformanceReviewStartRequest,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.address import (
    form_address,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_http.app import (
    create_app,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    LocalFormHost,
    LocalStore,
    build_finish,
    build_start,
    identity_key,
    initialize,
    load_settings,
)


@dataclass
class GoldenChain:
    settings_path: Path
    client: TestClient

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
        path = parts.path + suffix
        if payload is None:
            response = self.client.get(path)
        else:
            response = self.client.post(
                path, json=payload, headers={"Origin": f"http://{parts.netloc}"}
            )
        return response.status_code, response.content


@pytest.fixture
def apr_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "config" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    settings = load_settings(path)
    address = form_address(settings.form, settings.facts)

    def start_in_process(
        host: LocalFormHost, request: ModelAgentPerformanceReviewFormRequest
    ) -> ModelAgentPerformanceReviewFormResult:
        assert request.operation == "start"
        return ModelAgentPerformanceReviewFormResult(
            status="running",
            address=form_address(host.settings.form, host.settings.facts),
        )

    # The installed macOS probes exercise Seatbelt and daemon startup. These
    # chains exercise the typed handlers, routes and SQLite in hosted CI.
    monkeypatch.setattr(LocalFormHost, "handle", start_in_process)
    app = create_app(
        store=LocalStore(settings),
        clock=SYSTEM_CLOCK,
        settings=settings.form,
        facts=settings.facts,
        identity_key=identity_key(settings),
    )
    with TestClient(
        app, base_url=address.base_url, client=("127.0.0.1", 50000)
    ) as client:
        yield GoldenChain(path, client)
