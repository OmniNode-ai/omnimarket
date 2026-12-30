# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21146 -- the gateway's reads for the ticket node's close path."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation as Op,
)
from omnimarket.models.model_github_gateway_io import (
    ModelCheckRunAnnotationsResult,
    ModelCommitCheckRollupResult,
    ModelCommitParentsResult,
    ModelGithubGatewayRequest,
    ModelMergedPrSearchResult,
    ModelPrFilesResult,
    ModelPrHeadFactsResult,
    ModelRequiredContextsResult,
)
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omnimarket"
_SHA = "a" * 40

CLOSE_PATH_READ_RESULT_MODELS = {
    Op.PR_HEAD_FACTS: ModelPrHeadFactsResult,
    Op.PR_FILES: ModelPrFilesResult,
    Op.COMMIT_PARENTS: ModelCommitParentsResult,
    Op.MERGED_PR_SEARCH: ModelMergedPrSearchResult,
    Op.REQUIRED_CONTEXTS: ModelRequiredContextsResult,
    Op.COMMIT_CHECK_ROLLUP: ModelCommitCheckRollupResult,
    Op.CHECK_RUN_ANNOTATIONS: ModelCheckRunAnnotationsResult,
}

_FIELDS: dict[Op, dict[str, Any]] = {
    Op.PR_HEAD_FACTS: {"pr_number": 7},
    Op.PR_FILES: {"pr_number": 7},
    Op.COMMIT_PARENTS: {"head_sha": _SHA},
    Op.MERGED_PR_SEARCH: {"ticket_id": "OMN-1"},
    Op.REQUIRED_CONTEXTS: {"branch": "dev"},
    Op.COMMIT_CHECK_ROLLUP: {"head_sha": _SHA},
    Op.CHECK_RUN_ANNOTATIONS: {"check_run_id": 3},
}

_PULL = {
    "head": {"sha": _SHA, "ref": "omn-1-x"},
    "user": {"login": "a-bot"},
    "labels": [{"name": "l"}],
    "title": "fix(OMN-1): x",
}


class _Transport:
    """Answers each REST path with a recorded body; a status overrides it."""

    def __init__(self, statuses: dict[str, tuple[int, str]] | None = None) -> None:
        self.statuses = statuses or {}
        self.paths: list[str] = []

    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        path = request.path.split("?")[0]
        self.paths.append(path)
        for suffix, (status, message) in self.statuses.items():
            if path.endswith(suffix):
                return ModelGithubHttpResponse(
                    status=status, headers={}, body={"message": message}
                )
        body: dict[str, object]
        if path.endswith("/pulls/7"):
            body = dict(_PULL)
        elif path.endswith("/files"):
            body = {"value": [{"filename": "a.py", "status": "added"}]}
        elif "/git/commits/" in path:
            body = {"parents": [{"sha": "b" * 40}]}
        elif path == "/search/issues":
            body = {"total_count": 1, "items": [{"number": 7}]}
        elif path.endswith("/required_status_checks"):
            body = {"contexts": ["lint"], "checks": [{"context": "verify"}]}
        elif "/rules/branches/" in path:
            body = {
                "value": [
                    {
                        "type": "required_status_checks",
                        "parameters": {
                            "required_status_checks": [{"context": "CI Summary"}]
                        },
                    }
                ]
            }
        elif path.endswith("/check-suites"):
            body = {"check_suites": [{"id": 1, "head_branch": "omn-1-x"}]}
        elif path.endswith("/check-runs"):
            body = {
                "check_runs": [
                    {
                        "id": 2,
                        "name": "lint",
                        "status": "completed",
                        "conclusion": "success",
                        "check_suite": {"id": 1},
                    }
                ]
            }
        elif path.endswith("/annotations"):
            body = {"value": [{"message": "why"}]}
        else:
            raise AssertionError(f"unexpected path {path}")
        return ModelGithubHttpResponse(status=200, headers={}, body=body)


def _read(op: Op, transport: Any = None) -> Any:
    request = ModelGithubGatewayRequest(operation=op, repo=_REPO, **_FIELDS[op])
    return dispatch(request, transport or _Transport())


@pytest.mark.parametrize("op", list(CLOSE_PATH_READ_RESULT_MODELS))
def test_operation_returns_its_own_typed_shape(op: Op) -> None:
    result = _read(op)

    assert isinstance(result, CLOSE_PATH_READ_RESULT_MODELS[op])
    assert result.operation == op.value


@pytest.mark.parametrize("op", list(_FIELDS))
def test_operation_without_its_scope_field_is_refused(op: Op) -> None:
    with pytest.raises(ValueError, match="requires"):
        ModelGithubGatewayRequest(operation=op, repo=_REPO)


def test_reads_answer_what_github_holds() -> None:
    assert _read(Op.PR_HEAD_FACTS).labels == ["l"]
    assert _read(Op.PR_FILES).files[0].filename == "a.py"
    assert _read(Op.COMMIT_PARENTS).parents == ["b" * 40]
    assert _read(Op.MERGED_PR_SEARCH).prs[0].head_ref == "omn-1-x"
    contexts = _read(Op.REQUIRED_CONTEXTS)
    assert contexts.classic_contexts == ["lint", "verify"]
    assert contexts.rule_contexts == ["CI Summary"]
    rollup = _read(Op.COMMIT_CHECK_ROLLUP)
    assert rollup.check_runs[0].suite_id == rollup.check_suites[0].id == 1
    assert _read(Op.CHECK_RUN_ANNOTATIONS).messages == ["why"]


@pytest.mark.parametrize(
    ("status", "message"),
    [(404, "Branch not protected"), (404, "Branch not found"), (403, "Forbidden")],
)
def test_an_unread_protection_source_keeps_its_status_and_message(
    status: int, message: str
) -> None:
    transport = _Transport({"/required_status_checks": (status, message)})

    result = _read(Op.REQUIRED_CONTEXTS, transport)

    assert result.classic_contexts is None
    assert f"HTTP {status}: {message}" in result.classic_detail
    assert result.rule_contexts == ["CI Summary"]


def test_the_new_request_fields_stay_off_other_requests() -> None:
    """A gateway that predates these operations refuses an unknown field."""
    wire = ModelGithubGatewayRequest(
        operation=Op.MERGED_PR, repo=_REPO, pr_number=7
    ).model_dump(mode="json")

    assert not {"ticket_id", "check_run_id"} & set(wire)
