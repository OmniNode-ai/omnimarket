# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolver-backed verification for agent result claims."""

from __future__ import annotations

import re
import subprocess  # nosec: B404 - resolver executes fixed gh/git probes.
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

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
from omnimarket.nodes.node_claim_resolver.models import (
    EnumAgentClaimKind,
    EnumClaimResolutionStatus,
    ModelAgentClaim,
    ModelClaimResolutionRequest,
    ModelClaimResolutionResponse,
    ModelClaimResolutionResult,
)

# OMN-27153: PR state and check rollups are read through the GitHub gateway.
# A module attribute so a test can substitute a recorded gateway.
_default_gateway_client = HandlerGatewayReadClient
_GIT_TIMEOUT_SECONDS = 10
_GH_PR_VIEW_JSON_RE = re.compile(
    r"\bgh\s+pr\s+view\b(?=.*\s--json(?:=|\s))", re.IGNORECASE | re.DOTALL
)


class CommandRunner(Protocol):
    """Small protocol for injecting subprocess execution in tests."""

    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: str | None,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        """Run a command and return a CompletedProcess."""


def _default_runner(
    args: Sequence[str],
    *,
    cwd: str | None,
    timeout: int,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec: B603 - args are fixed resolver probes.
        list(args),
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
        timeout=timeout,
    )


class HandlerClaimResolver:
    """Verify normalized agent claims against concrete evidence surfaces."""

    def __init__(
        self,
        command_runner: CommandRunner | None = None,
        gateway: HandlerGatewayReadClient | None = None,
    ) -> None:
        self._run = command_runner or _default_runner
        self._gateway = gateway if gateway is not None else _default_gateway_client()

    def handle(
        self, request: ModelClaimResolutionRequest
    ) -> ModelClaimResolutionResponse:
        """Resolve all claims and return failed claims as mismatches."""
        results = tuple(self._verify_claim(claim, request) for claim in request.claims)
        mismatches = tuple(
            result
            for result in results
            if result.status is EnumClaimResolutionStatus.FAILED
        )
        return ModelClaimResolutionResponse(results=results, mismatches=mismatches)

    def _verify_claim(
        self,
        claim: ModelAgentClaim,
        request: ModelClaimResolutionRequest,
    ) -> ModelClaimResolutionResult:
        if claim.kind is EnumAgentClaimKind.PR_MERGED:
            return self._verify_pr_state(claim, request, expected_state="MERGED")
        if claim.kind is EnumAgentClaimKind.PR_OPENED:
            return self._verify_pr_exists(claim, request)
        if claim.kind is EnumAgentClaimKind.CI_PASSING:
            return self._verify_ci_passing(claim, request)
        if claim.kind is EnumAgentClaimKind.COMMIT_SHA:
            return self._verify_commit_sha(claim, request)
        if claim.kind is EnumAgentClaimKind.FILE_COMMITTED:
            return self._verify_file_committed(claim, request)
        if claim.kind is EnumAgentClaimKind.BLOCKER_ON_X:
            return self._verify_blocker_evidence(claim)
        if claim.kind is EnumAgentClaimKind.THREAD_RESOLVED:
            return self._verify_thread_resolved(claim)
        if claim.kind is EnumAgentClaimKind.LINEAR_STATE:
            return self._verify_linear_state(claim)
        return _skipped(claim, "unsupported claim kind")

    def _verify_pr_state(
        self,
        claim: ModelAgentClaim,
        request: ModelClaimResolutionRequest,
        *,
        expected_state: str,
    ) -> ModelClaimResolutionResult:
        parsed = _parse_pr_ref(claim.ref, request.repo_hint)
        if parsed is None:
            return _skipped(claim, "PR claim lacks repository context")
        repo, number = parsed
        data_result = self._gh_pr_view(claim, repo, number)
        if isinstance(data_result, ModelClaimResolutionResult):
            return data_result
        actual_state = str(data_result.get("state", "")).upper()
        if actual_state == expected_state:
            return _verified(
                claim,
                f"PR {repo}#{number} state matched {expected_state}",
                expected=expected_state,
                actual=actual_state,
            )
        return _failed(
            claim,
            f"PR {repo}#{number} state mismatch",
            expected=expected_state,
            actual=actual_state or None,
        )

    def _verify_pr_exists(
        self,
        claim: ModelAgentClaim,
        request: ModelClaimResolutionRequest,
    ) -> ModelClaimResolutionResult:
        parsed = _parse_pr_ref(claim.ref, request.repo_hint)
        if parsed is None:
            return _skipped(claim, "PR claim lacks repository context")
        repo, number = parsed
        data_result = self._gh_pr_view(claim, repo, number)
        if isinstance(data_result, ModelClaimResolutionResult):
            return data_result
        state = str(data_result.get("state", "")).upper()
        return _verified(
            claim,
            f"PR {repo}#{number} exists",
            expected="exists",
            actual=state or "exists",
        )

    def _verify_ci_passing(
        self,
        claim: ModelAgentClaim,
        request: ModelClaimResolutionRequest,
    ) -> ModelClaimResolutionResult:
        parsed = _parse_pr_ref(claim.ref, request.repo_hint)
        if parsed is None:
            return _skipped(claim, "CI claim lacks repository context")
        repo, number = parsed
        read = self._gateway_read(
            claim, repo, number, EnumGithubGatewayOperation.CI_CHECKS
        )
        if isinstance(read, ModelClaimResolutionResult):
            return read
        if not isinstance(read, ModelCiChecksResult):
            return _failed(
                claim,
                "CI checks answer was not a ci_checks result",
                actual=read.operation,
            )
        if read.total == 0:
            return _failed(
                claim, "CI checks were absent", expected="one or more checks"
            )
        if read.overall != "green":
            actual = ", ".join(read.failing_contexts) or f"{read.pending} pending"
            return _failed(
                claim,
                f"CI checks failing for {repo}#{number}",
                expected="all checks successful",
                actual=actual,
            )
        return _verified(
            claim,
            f"CI checks passing for {repo}#{number}",
            expected="all checks successful",
            actual=f"{read.total} checks successful",
        )

    def _verify_commit_sha(
        self,
        claim: ModelAgentClaim,
        request: ModelClaimResolutionRequest,
    ) -> ModelClaimResolutionResult:
        repo_root = _repo_root(request)
        proc = self._run(
            ["git", "cat-file", "-e", f"{claim.ref}^{{commit}}"],
            cwd=repo_root,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
        if proc.returncode == 0:
            return _verified(claim, "commit exists in repository", actual=claim.ref)
        return _failed(
            claim,
            "commit SHA was not found in repository",
            expected="reachable commit",
            actual=proc.stderr.strip()[:300] or f"git exit {proc.returncode}",
        )

    def _verify_file_committed(
        self,
        claim: ModelAgentClaim,
        request: ModelClaimResolutionRequest,
    ) -> ModelClaimResolutionResult:
        repo_root = _repo_root(request)
        normalized = str(Path(claim.ref))
        proc = self._run(
            ["git", "cat-file", "-e", f"HEAD:{normalized}"],
            cwd=repo_root,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
        if proc.returncode == 0:
            return _verified(claim, "file exists in HEAD", actual=normalized)
        return _failed(
            claim,
            "file was not committed in HEAD",
            expected=f"HEAD:{normalized}",
            actual=proc.stderr.strip()[:300] or f"git exit {proc.returncode}",
        )

    def _gateway_read(
        self,
        claim: ModelAgentClaim,
        repo: str,
        number: str,
        operation: EnumGithubGatewayOperation,
    ) -> GithubGatewayResult | ModelClaimResolutionResult:
        try:
            request = ModelGithubGatewayRequest(
                operation=operation, repo=_gh_repo(repo), pr_number=int(number)
            )
        except (ValueError, ValidationError) as exc:
            return _failed(
                claim, f"PR reference {repo}#{number} is invalid", actual=str(exc)[:300]
            )
        try:
            return self._gateway.read(request)
        except GatewayReadError as exc:
            return _failed(
                claim,
                f"PR {repo}#{number} not found on GitHub",
                expected="gateway read success",
                actual=str(exc)[:300],
            )

    def _gh_pr_view(
        self,
        claim: ModelAgentClaim,
        repo: str,
        number: str,
    ) -> dict[str, object] | ModelClaimResolutionResult:
        read = self._gateway_read(
            claim, repo, number, EnumGithubGatewayOperation.MERGED_PR
        )
        if isinstance(read, ModelClaimResolutionResult):
            return read
        if not isinstance(read, ModelMergedPrResult):
            return _failed(
                claim, "PR answer was not a merged_pr result", actual=read.operation
            )
        return {
            "state": read.state,
            "number": read.pr_number,
            "headRefOid": read.head_sha,
        }

    @staticmethod
    def _verify_blocker_evidence(
        claim: ModelAgentClaim,
    ) -> ModelClaimResolutionResult:
        usable_evidence = tuple(
            evidence
            for evidence in claim.evidence
            if _GH_PR_VIEW_JSON_RE.search(evidence)
        )
        if not usable_evidence:
            return _failed(
                claim,
                "blocker claim lacks quoted gh pr view --json evidence",
                expected="quoted gh pr view --json evidence",
                actual="absent",
            )
        return _verified(
            claim,
            "blocker claim includes quoted gh pr view --json evidence",
            evidence=usable_evidence,
        )

    @staticmethod
    def _verify_thread_resolved(
        claim: ModelAgentClaim,
    ) -> ModelClaimResolutionResult:
        if not claim.evidence:
            return _skipped(
                claim,
                "thread resolver requires GraphQL evidence in this bounded slice",
            )
        evidence_text = "\n".join(claim.evidence)
        if re.search(r'"(?:isResolved|resolved)"\s*:\s*true', evidence_text):
            return _verified(claim, "thread evidence marks the thread resolved")
        return _failed(
            claim,
            "thread evidence does not mark the thread resolved",
            expected="resolved true",
            actual=evidence_text[:300],
        )

    @staticmethod
    def _verify_linear_state(
        claim: ModelAgentClaim,
    ) -> ModelClaimResolutionResult:
        if claim.expected is None:
            return _skipped(claim, "linear_state claim lacks expected state")
        if not claim.evidence:
            return _skipped(
                claim,
                "Linear API resolver is not wired in this bounded slice",
                expected=claim.expected,
            )
        evidence_text = "\n".join(claim.evidence)
        if re.search(
            rf'"(?:state|name)"\s*:\s*"{re.escape(claim.expected)}"',
            evidence_text,
            re.IGNORECASE,
        ):
            return _verified(
                claim,
                "Linear evidence matches expected state",
                expected=claim.expected,
                actual=claim.expected,
            )
        return _failed(
            claim,
            "Linear evidence does not match expected state",
            expected=claim.expected,
            actual=evidence_text[:300],
        )


def _parse_pr_ref(ref: str, repo_hint: str | None) -> tuple[str, str] | None:
    repo, sep, number = ref.partition("#")
    if not sep:
        return None
    if not repo:
        repo = repo_hint or ""
    if not repo or not number.isdigit():
        return None
    return repo, number


def _gh_repo(repo: str) -> str:
    if "/" in repo:
        return repo
    return f"OmniNode-ai/{repo}"


def _repo_root(request: ModelClaimResolutionRequest) -> str | None:
    return request.repo_root or None


def _verified(
    claim: ModelAgentClaim,
    reason: str,
    *,
    expected: str | None = None,
    actual: str | None = None,
    evidence: tuple[str, ...] = (),
) -> ModelClaimResolutionResult:
    return ModelClaimResolutionResult(
        claim=claim,
        status=EnumClaimResolutionStatus.VERIFIED,
        reason=reason,
        expected=expected,
        actual=actual,
        evidence=evidence,
    )


def _failed(
    claim: ModelAgentClaim,
    reason: str,
    *,
    expected: str | None = None,
    actual: str | None = None,
    evidence: tuple[str, ...] = (),
) -> ModelClaimResolutionResult:
    return ModelClaimResolutionResult(
        claim=claim,
        status=EnumClaimResolutionStatus.FAILED,
        reason=reason,
        expected=expected,
        actual=actual,
        evidence=evidence,
    )


def _skipped(
    claim: ModelAgentClaim,
    reason: str,
    *,
    expected: str | None = None,
    actual: str | None = None,
) -> ModelClaimResolutionResult:
    return ModelClaimResolutionResult(
        claim=claim,
        status=EnumClaimResolutionStatus.SKIPPED,
        reason=reason,
        expected=expected,
        actual=actual,
    )


__all__ = ["CommandRunner", "HandlerClaimResolver"]
