# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27099: a stuck-class (five-whys / hard-issue) request routes to a Claude API backend.

Known bad: a hard-issue request that names no API backend and has no declared route is refused.
Known good: the same request with a declared route resolves the backend's ordered key slots,
and the failover answers from slot 2 past a drained key 1.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.handlers.routing import hard_issue_route_check as check
from omnimarket.models.delegation.model_claude_api_overlay import ModelClaudeApiOverlay

pytestmark = pytest.mark.unit

_REFS = ("llm.anthropic.api_key_1", "llm.anthropic.api_key_2")


def _overlay(routes: list[dict[str, str]]) -> ModelClaudeApiOverlay:
    return ModelClaudeApiOverlay.model_validate(
        {
            "backends": [
                {
                    "backend_id": "claude-api-fable",
                    "model_name": "claude-fable-5-2",
                    "endpoint_url": "https://api.anthropic.com/v1/messages",
                    "tier": "frontier_api",
                    "timeout_ms": 600000,
                    "max_tokens": 64000,
                    "capabilities": ["reasoning"],
                    "keys": [
                        {"key_ref": r, "workspace_id": f"wrkspc_{n}"}
                        for n, r in enumerate(_REFS)
                    ],
                }
            ],
            "hard_issue_routes": routes,
        }
    )


def _request(**over: Any) -> check.ModelHardIssueRequest:
    return check.ModelHardIssueRequest.model_validate(
        {"task_kind": "five_whys", **over}
    )


def test_hard_issue_route_known_bad_names_no_api_backend_is_refused() -> None:
    verdict = check.check_hard_issue_route(_request(), _overlay([]))
    assert not verdict.admitted
    assert verdict.reason == "hard_issue_names_no_api_backend"


def test_hard_issue_route_pinned_to_a_non_api_backend_is_refused() -> None:
    verdict = check.check_hard_issue_route(
        _request(backend_id="local-coder"), _overlay([])
    )
    assert not verdict.admitted
    assert verdict.reason == "hard_issue_names_no_api_backend"


def test_hard_issue_route_known_good_declared_route_resolves_the_key_slots() -> None:
    overlay = _overlay([{"task_kind": "five_whys", "backend_id": "claude-api-fable"}])
    verdict = check.check_hard_issue_route(_request(), overlay)
    assert verdict.admitted
    assert verdict.backend_id == "claude-api-fable"
    assert verdict.credential_refs == _REFS


def test_hard_issue_route_an_explicit_api_pin_is_admitted() -> None:
    verdict = check.check_hard_issue_route(
        _request(backend_id="claude-api-fable"), _overlay([])
    )
    assert verdict.admitted
    assert verdict.credential_refs == _REFS


def test_hard_issue_route_an_ordinary_request_is_not_judged() -> None:
    verdict = check.check_hard_issue_route(_request(task_kind="document"), _overlay([]))
    assert verdict.admitted
    assert verdict.backend_id is None


def test_hard_issue_route_a_route_to_an_undeclared_backend_is_refused() -> None:
    with pytest.raises(ValidationError):
        _overlay([{"task_kind": "five_whys", "backend_id": "claude-api-nope"}])


def test_hard_issue_route_a_duplicate_route_is_refused() -> None:
    route = {"task_kind": "five_whys", "backend_id": "claude-api-fable"}
    with pytest.raises(ValidationError):
        _overlay([route, route])


def test_hard_issue_route_the_samples_pass_and_fail_over_past_a_drained_key() -> None:
    assert check.run_samples() == []


def test_hard_issue_route_the_samples_catch_a_check_that_admits_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def admit_all(request: Any, overlay: Any) -> check.ModelHardIssueRouteVerdict:
        return check.ModelHardIssueRouteVerdict(admitted=True, reason="admitted")

    monkeypatch.setattr(check, "check_hard_issue_route", admit_all)
    assert check.run_samples()
