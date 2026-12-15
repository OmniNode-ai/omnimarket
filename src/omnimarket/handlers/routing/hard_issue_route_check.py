# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The route check for stuck-class requests (OMN-27099).

A hard-issue request (a five-whys, a hard issue, a stuck class) goes to a Claude API backend:
either the request pins one, or the delegation routing overlay's ``claude_api.hard_issue_routes``
declares one for its task kind. A request that names none is refused. ``run_samples`` is the
check's own proof: a known-bad request is refused, a known-good one resolves the backend's key
slots and the ordered-key failover answers from slot 2 past a drained key 1. Wired as a CI step
and a pre-commit hook; ``python -m omnimarket.handlers.routing.hard_issue_route_check`` exits 1
on any problem.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.models.delegation.model_claude_api_overlay import ModelClaudeApiOverlay
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.credential_failover import (
    run_across_credentials,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)

HARD_ISSUE_KINDS: frozenset[str] = frozenset({"five_whys", "hard_issue", "stuck_class"})
REASON_NO_API_BACKEND = "hard_issue_names_no_api_backend"
_REFS = ("llm.anthropic.api_key_1", "llm.anthropic.api_key_2")


class ModelHardIssueRequest(BaseModel):
    """The routing facts of one request: its task kind and the backend it pins, if any."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_kind: str
    backend_id: str | None = None


class ModelHardIssueRouteVerdict(BaseModel):
    """Admitted or refused, with the resolved backend and its ordered key names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    admitted: bool
    reason: str
    backend_id: str | None = None
    credential_refs: tuple[str, ...] = ()


def check_hard_issue_route(
    request: ModelHardIssueRequest, overlay: ModelClaudeApiOverlay | None
) -> ModelHardIssueRouteVerdict:
    """Refuse a stuck-class request that resolves to no declared Claude API backend."""
    if request.task_kind not in HARD_ISSUE_KINDS:
        return ModelHardIssueRouteVerdict(admitted=True, reason="admitted")
    refused = ModelHardIssueRouteVerdict(admitted=False, reason=REASON_NO_API_BACKEND)
    if overlay is None:
        return refused
    backend_id = request.backend_id or overlay.route_for(request.task_kind)
    backend = overlay.backend(backend_id) if backend_id else None
    if backend is None:
        return refused
    return ModelHardIssueRouteVerdict(
        admitted=True,
        reason="admitted",
        backend_id=backend.backend_id,
        credential_refs=tuple(k.key_ref for k in backend.keys),
    )


def _overlay(routes: list[dict[str, str]]) -> ModelClaudeApiOverlay:
    return ModelClaudeApiOverlay.model_validate(
        {
            "backends": [
                {
                    "backend_id": "claude-api-fable",
                    "model_name": "claude-fable-5-2",
                    "endpoint_url": "https://api.anthropic.com/v1/messages",  # url-authority-ok: sample overlay for the wired check, no request is sent
                    "tier": "frontier_api",
                    "timeout_ms": 600000,
                    "max_tokens": 64000,
                    "capabilities": ["reasoning"],
                    "keys": [
                        {"key_ref": ref, "workspace_id": f"wrkspc_{n}"}
                        for n, ref in enumerate(_REFS, 1)
                    ],
                }
            ],
            "hard_issue_routes": routes,
        }
    )


def _failover_slot(refs: Sequence[str]) -> int | None:
    """Run one request over the resolved key names with key 1 drained; return the answering slot."""
    request = ModelLlmDelegationCallRequest(
        request_id="sample",
        correlation_id="sample",
        causation_id="sample",
        model_id="claude-fable-5-2",
        endpoint_ref="https://api.anthropic.com/v1/messages",  # url-authority-ok: sample request for the wired check, no request is sent
        prompt="sample",
        prompt_hash="sample",
        task_type="reasoning",
        timeout_seconds=30.0,
        model_tier="claude",
        provider="claude-api-fable",
        credential_refs=tuple(refs),
        inference_protocol="anthropic_messages",
    )

    def call_once(req: ModelLlmDelegationCallRequest) -> ModelLlmDelegationCallResult:
        if req.secret_ref == refs[0]:
            return ModelLlmDelegationCallResult(
                request_id=req.request_id,
                success=False,
                endpoint_healthy=True,
                http_status=402,
                error_message="credit balance is too low",
            )
        return ModelLlmDelegationCallResult(
            request_id=req.request_id, success=True, endpoint_healthy=True
        )

    return run_across_credentials(request, call_once).credential_slot


def run_samples() -> list[str]:
    """The known-bad and known-good samples; every returned line is a problem."""
    problems: list[str] = []
    bad = check_hard_issue_route(
        ModelHardIssueRequest(task_kind="five_whys"), _overlay([])
    )
    if bad.admitted:
        problems.append(
            "known-bad: a hard-issue request naming no API backend was admitted"
        )
    good_overlay = _overlay(
        [{"task_kind": "five_whys", "backend_id": "claude-api-fable"}]
    )
    good = check_hard_issue_route(
        ModelHardIssueRequest(task_kind="five_whys"), good_overlay
    )
    if not good.admitted or good.credential_refs != _REFS:
        problems.append(
            "known-good: a routed hard-issue request did not resolve the key slots"
        )
        return problems
    slot = _failover_slot(good.credential_refs)
    if slot != 2:
        problems.append(
            f"known-good: failover past the drained key answered slot {slot}, not 2"
        )
    return problems


def main() -> int:
    problems = run_samples()
    lines = problems or [
        "hard-issue route check: known-bad refused, known-good admitted, failover answered slot 2"
    ]
    sys.stdout.write("\n".join(lines) + "\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
