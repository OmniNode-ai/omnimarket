# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Unit tests for node_claim_resolver."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from io import StringIO
from typing import cast

import pytest

from omnimarket.handlers.scm.handler_gateway_read_client import (
    GatewayReadError,
    HandlerGatewayReadClient,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    GithubGatewayResult,
    ModelCiChecksResult,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from omnimarket.nodes.node_claim_resolver import __main__ as claim_resolver_main
from omnimarket.nodes.node_claim_resolver.handlers.handler_claim_resolver import (
    HandlerClaimResolver,
)
from omnimarket.nodes.node_claim_resolver.models import (
    EnumAgentClaimKind,
    EnumClaimResolutionStatus,
    ModelAgentClaim,
    ModelClaimResolutionRequest,
)

pytestmark = pytest.mark.unit


class FakeRunner:
    def __init__(
        self, responses: dict[tuple[str, ...], subprocess.CompletedProcess[str]]
    ):
        self.responses = responses
        self.calls: list[tuple[str, ...]] = []

    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: str | None,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        key = tuple(args)
        self.calls.append(key)
        return self.responses.get(
            key,
            subprocess.CompletedProcess(list(args), 1, "", "missing fake response"),
        )


def _request(*claims: ModelAgentClaim) -> ModelClaimResolutionRequest:
    return ModelClaimResolutionRequest(
        claims=claims,
        repo_hint="omniclaude",
        repo_root="/repo",
    )


class FakeGateway:
    """Gateway stub: ``read(request)`` answers from a per-operation result."""

    def __init__(self, *results: GithubGatewayResult | GatewayReadError) -> None:
        self.results = list(results)
        self.requests: list[ModelGithubGatewayRequest] = []

    def read(self, request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        self.requests.append(request)
        result = self.results.pop(0)
        if isinstance(result, GatewayReadError):
            raise result
        return result


def _merged(number: int, *, state: str = "MERGED") -> ModelMergedPrResult:
    return ModelMergedPrResult(
        repo="OmniNode-ai/omniclaude",
        pr_number=number,
        state=state,
        merged=state == "MERGED",
        head_sha="abc1234",
        head_ref="feature",
        base_ref="main",
    )


def _resolver(
    *results: GithubGatewayResult | GatewayReadError,
) -> tuple[HandlerClaimResolver, FakeGateway]:
    gateway = FakeGateway(*results)
    resolver = HandlerClaimResolver(
        FakeRunner({}),
        gateway=cast(HandlerGatewayReadClient, gateway),
    )
    return resolver, gateway


def test_pr_merged_passes_when_github_state_is_merged() -> None:
    resolver, gateway = _resolver(_merged(12))

    result = resolver.handle(
        _request(
            ModelAgentClaim(kind=EnumAgentClaimKind.PR_MERGED, ref="omniclaude#12")
        )
    )

    assert result.mismatches == ()
    assert result.results[0].status is EnumClaimResolutionStatus.VERIFIED
    assert gateway.requests[0].operation is EnumGithubGatewayOperation.MERGED_PR
    assert gateway.requests[0].repo == "OmniNode-ai/omniclaude"
    assert gateway.requests[0].pr_number == 12


def test_pr_merged_fails_when_github_state_is_open() -> None:
    resolver, _ = _resolver(_merged(12, state="OPEN"))

    result = resolver.handle(
        _request(
            ModelAgentClaim(kind=EnumAgentClaimKind.PR_MERGED, ref="omniclaude#12")
        )
    )

    assert len(result.mismatches) == 1
    assert result.mismatches[0].actual == "OPEN"


def test_pr_opened_passes_when_pr_exists() -> None:
    resolver, _ = _resolver(_merged(77, state="OPEN"))

    result = resolver.handle(
        _request(
            ModelAgentClaim(kind=EnumAgentClaimKind.PR_OPENED, ref="omniclaude#77")
        )
    )

    assert result.results[0].status is EnumClaimResolutionStatus.VERIFIED


def test_pr_opened_fails_when_gateway_cannot_read() -> None:
    resolver, _ = _resolver(GatewayReadError("gateway merged_pr: HTTP 404"))

    result = resolver.handle(
        _request(
            ModelAgentClaim(kind=EnumAgentClaimKind.PR_OPENED, ref="omniclaude#77")
        )
    )

    assert len(result.mismatches) == 1
    assert "HTTP 404" in str(result.mismatches[0].actual)


def _ci(*, failing: list[str], passed: int) -> ModelCiChecksResult:
    return ModelCiChecksResult(
        repo="OmniNode-ai/omniclaude",
        pr_number=77,
        overall="red" if failing else "green",
        total=passed + len(failing),
        passed=passed,
        failed=len(failing),
        pending=0,
        failing_contexts=failing,
    )


def test_ci_passing_fails_on_failing_check() -> None:
    resolver, gateway = _resolver(_ci(failing=["tests"], passed=1))

    result = resolver.handle(
        _request(
            ModelAgentClaim(kind=EnumAgentClaimKind.CI_PASSING, ref="omniclaude#77")
        )
    )

    assert len(result.mismatches) == 1
    assert result.mismatches[0].actual == "tests"
    assert gateway.requests[0].operation is EnumGithubGatewayOperation.CI_CHECKS


def test_ci_passing_partial_rollup_unread_is_not_verified() -> None:
    # No failing and no pending rows: the verdict alone must hold the claim.
    unread = _ci(failing=[], passed=2).model_copy(update={"overall": "unread"})
    resolver, _ = _resolver(unread)

    result = resolver.handle(
        _request(
            ModelAgentClaim(kind=EnumAgentClaimKind.CI_PASSING, ref="omniclaude#77")
        )
    )

    assert len(result.mismatches) == 1


def test_ci_passing_verifies_green_rollup() -> None:
    resolver, _ = _resolver(_ci(failing=[], passed=2))

    result = resolver.handle(
        _request(
            ModelAgentClaim(kind=EnumAgentClaimKind.CI_PASSING, ref="omniclaude#77")
        )
    )

    assert result.mismatches == ()


def test_commit_sha_passes_when_git_finds_commit() -> None:
    cmd = ("git", "cat-file", "-e", "abc1234^{commit}")
    resolver = HandlerClaimResolver(
        FakeRunner({cmd: subprocess.CompletedProcess(list(cmd), 0, "", "")})
    )

    result = resolver.handle(
        _request(ModelAgentClaim(kind=EnumAgentClaimKind.COMMIT_SHA, ref="abc1234"))
    )

    assert result.results[0].status is EnumClaimResolutionStatus.VERIFIED


def test_file_committed_fails_when_head_path_missing() -> None:
    cmd = ("git", "cat-file", "-e", "HEAD:plugins/onex/hooks/lib/missing.py")
    resolver = HandlerClaimResolver(
        FakeRunner(
            {
                cmd: subprocess.CompletedProcess(
                    list(cmd), 128, "", "fatal: path does not exist"
                )
            }
        )
    )

    result = resolver.handle(
        _request(
            ModelAgentClaim(
                kind=EnumAgentClaimKind.FILE_COMMITTED,
                ref="plugins/onex/hooks/lib/missing.py",
            )
        )
    )

    assert len(result.mismatches) == 1
    assert result.mismatches[0].expected == "HEAD:plugins/onex/hooks/lib/missing.py"


def test_blocker_on_x_fails_without_quoted_gh_json_evidence() -> None:
    resolver = HandlerClaimResolver(FakeRunner({}))

    result = resolver.handle(
        _request(ModelAgentClaim(kind=EnumAgentClaimKind.BLOCKER_ON_X, ref="OMN-9107"))
    )

    assert len(result.mismatches) == 1
    assert "gh pr view --json" in result.mismatches[0].reason


def test_blocker_on_x_passes_with_quoted_gh_json_evidence() -> None:
    resolver = HandlerClaimResolver(FakeRunner({}))

    result = resolver.handle(
        _request(
            ModelAgentClaim(
                kind=EnumAgentClaimKind.BLOCKER_ON_X,
                ref="OMN-9107",
                evidence=("gh pr view 12 --repo OmniNode-ai/omniclaude --json state",),
            )
        )
    )

    assert result.mismatches == ()
    assert result.results[0].status is EnumClaimResolutionStatus.VERIFIED


def test_thread_resolved_passes_with_graphql_resolved_evidence() -> None:
    resolver = HandlerClaimResolver(FakeRunner({}))

    result = resolver.handle(
        _request(
            ModelAgentClaim(
                kind=EnumAgentClaimKind.THREAD_RESOLVED,
                ref="PRRT_abc",
                evidence=('{"isResolved": true}',),
            )
        )
    )

    assert result.results[0].status is EnumClaimResolutionStatus.VERIFIED


def test_thread_resolved_fails_with_unresolved_graphql_evidence() -> None:
    resolver = HandlerClaimResolver(FakeRunner({}))

    result = resolver.handle(
        _request(
            ModelAgentClaim(
                kind=EnumAgentClaimKind.THREAD_RESOLVED,
                ref="PRRT_abc",
                evidence=('{"isResolved": false}',),
            )
        )
    )

    assert len(result.mismatches) == 1
    assert result.results[0].status is EnumClaimResolutionStatus.FAILED


def test_linear_state_skips_without_api_evidence() -> None:
    resolver = HandlerClaimResolver(FakeRunner({}))

    result = resolver.handle(
        _request(
            ModelAgentClaim(
                kind=EnumAgentClaimKind.LINEAR_STATE,
                ref="OMN-9107",
                expected="Done",
            )
        )
    )

    assert result.mismatches == ()
    assert result.results[0].status is EnumClaimResolutionStatus.SKIPPED


def test_linear_state_fails_with_conflicting_api_evidence() -> None:
    resolver = HandlerClaimResolver(FakeRunner({}))

    result = resolver.handle(
        _request(
            ModelAgentClaim(
                kind=EnumAgentClaimKind.LINEAR_STATE,
                ref="OMN-9107",
                expected="Done",
                evidence=('{"state":"Todo"}',),
            )
        )
    )

    assert len(result.mismatches) == 1
    assert result.results[0].status is EnumClaimResolutionStatus.FAILED
    assert result.mismatches[0].expected == "Done"


def test_cli_reports_runtime_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    request = ModelClaimResolutionRequest(claims=()).model_dump_json()
    monkeypatch.setattr(sys, "stdin", StringIO(request))

    class RaisingResolver:
        def handle(self, request: ModelClaimResolutionRequest) -> None:
            raise RuntimeError("boom")

    monkeypatch.setattr(
        "omnimarket.nodes.node_claim_resolver.container.container_claim_resolver.HandlerClaimResolver",
        RaisingResolver,
    )

    assert claim_resolver_main.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "CLAIM_RESOLVER_RUNTIME_ERROR:boom" in captured.err
