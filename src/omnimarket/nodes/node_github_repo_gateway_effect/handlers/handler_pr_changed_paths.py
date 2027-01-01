# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one stable comparison. A shortened result cannot establish proof."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from omnimarket.github_landing.github_landing_requests import (
    GithubLandingRequestError,
    next_page_request,
    pull_request_request,
)
from omnimarket.models.model_github_gateway_io import ModelGithubGatewayRequest
from omnimarket.models.model_pr_changed_paths import ModelPrChangedPathsResult
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_changed_paths_question import (
    ModelChangedPathsQuestion,
)
from omnimarket.nodes.node_github_repo_gateway_effect.read_operations import _checked
from omnimarket.nodes.node_github_repo_gateway_effect.transport import (
    GitHubReadTransportProtocol,
)
from omnimarket.nodes.node_github_repo_write_effect.services.lab_parity import (
    pr_files_request,
)


class HandlerPrChangedPaths:
    """All changed paths of one head against its base, or a named refusal."""

    def handle(self, question: ModelChangedPathsQuestion) -> ModelPrChangedPathsResult:
        return self.read_changed_paths(question.transport, question.request)

    @staticmethod
    def _paths(
        transport: GitHubReadTransportProtocol, repo: str, number: int, count: int
    ) -> tuple[str, ...] | None:
        page = pr_files_request(repo, number)
        path = urlsplit(page.path).path
        seen: set[str] = set()
        names: dict[str, None] = {}
        while True:
            if page.path in seen or urlsplit(page.path).path != path:
                return None
            seen.add(page.path)
            response = transport.send_sync(page)
            data = _checked(page, response).get("value")
            if not isinstance(data, list) or (not data and count):
                return None
            for item in data:
                name = item.get("filename") if isinstance(item, dict) else None
                if not isinstance(name, str) or not name or name in names:
                    return None
                names[name] = None
            try:
                more = next_page_request(response)
            except GithubLandingRequestError:
                return None
            if more is None:
                return tuple(names) if len(names) == count else None
            if len(names) >= count:
                return None
            page = more

    @staticmethod
    def read_changed_paths(
        transport: GitHubReadTransportProtocol, request: ModelGithubGatewayRequest
    ) -> ModelPrChangedPathsResult:
        number, head, branch = request.pr_number, request.head_sha, request.branch
        if not number or not head or not branch:
            raise ValueError("pr_changed_paths requires number, head and base")
        repo = request.repo
        subject = pull_request_request(repo, number)
        before = _checked(subject, transport.send_sync(subject))
        result = ModelPrChangedPathsResult(
            repo=repo,
            pr_number=number,
            head_sha=head,
            base_ref=branch,
            refusal="subject_unread",
        )
        base = before.get("base")
        source = before.get("head")
        count = before.get("changed_files")
        if (
            not isinstance(base, dict)
            or not isinstance(source, dict)
            or type(before.get("number")) is not int
            or type(count) is not int
            or count < 0
        ):
            return result
        owner = base.get("repo")
        base_sha = base.get("sha")
        if (
            not isinstance(owner, dict)
            or not isinstance(base_sha, str)
            or not re.fullmatch("[0-9a-f]{40}", base_sha)
        ):
            return result
        changed = result.model_copy(update={"refusal": "subject_changed"})
        if (
            before.get("number"),
            owner.get("full_name"),
            source.get("sha"),
            base.get("ref"),
        ) != (number, repo, head, branch):
            return changed
        names = HandlerPrChangedPaths._paths(transport, repo, number, count)
        if names is None:
            return result.model_copy(update={"refusal": "paths_incomplete"})
        after = _checked(subject, transport.send_sync(subject))
        end_base, end_head = after.get("base"), after.get("head")
        if not isinstance(end_base, dict) or not isinstance(end_head, dict):
            return result
        end_owner = end_base.get("repo")
        if not isinstance(end_owner, dict):
            return result
        if (
            type(after.get("number")) is not int
            or type(after.get("changed_files")) is not int
            or (
                after.get("number"),
                end_owner.get("full_name"),
                end_head.get("sha"),
                end_base.get("ref"),
                end_base.get("sha"),
                after.get("changed_files"),
            )
            != (number, repo, head, branch, base_sha, count)
        ):
            return changed
        return ModelPrChangedPathsResult(
            repo=repo,
            pr_number=number,
            head_sha=head,
            base_ref=branch,
            base_sha=base_sha,
            total_count=count,
            paths=names,
        )
