# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26736: the write door refuses a public text that lists open weaknesses.

The handler runs on a recorded fake transport with the node's shipped contract, so the words that are looked for
are the declared ones. Every example text is made up and names nothing real.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.models.model_repo_write_io import ModelCheckRunOutput
from omnimarket.nodes.node_github_repo_write_effect.handlers.handler_github_repo_write import (
    HandlerGithubRepoWriteEffect,
)
from omnimarket.nodes.node_github_repo_write_effect.models import (
    EnumRepoWriteMode,
    EnumRepoWriteOperation,
    EnumRepoWriteRefusal,
    ModelRepoWriteCompleted,
    ModelRepoWriteConfig,
    ModelRepoWriteFailed,
    ModelRepoWriteRequest,
)

pytestmark = pytest.mark.unit

_REPO = "example-org/example-repo"
_HEAD = "a" * 40
_NOW = 1_791_000_000.0

_LISTED = "## Known vulnerabilities\n\n- the example widget\n- the example gadget\n"
_REFUSED = [
    _LISTED,
    "Open weaknesses: the example widget, the example gadget",
    "**Remaining security gaps:**\n1. the example widget",
    "This leaves three known vulnerabilities in the example widget.",
    "This leaves 3 known vulnerabilities in the example widget.",
    "Three Known Vulnerabilities stay in the example widget.",
    "Open WEAKNESSES: the example widget",
    "## Known vulnerabilities\n\n* the example widget\n",
    "## Known vulnerabilities\n\n+ the example widget\n",
    "## Known vulnerabilities\n\n| the example widget |\n",
    "**Known vulnerabilities**\n\n- the example widget\n",
]
_PASSED = [
    "The example widget now checks its input before it writes.\n\n- adds the check\n- adds two tests",
    "## Known vulnerabilities\n\n- none\n",
    "No known vulnerabilities: the scan of the example widget returned nothing.",
    "This repairs a weakness in the example widget.",
    "## Vulnerabilities\n\n- the example widget\n",
    "Open weaknesses: none",
    "## Known vulnerabilities\n\nThe scan of the example widget has not run yet.\n",
    "**Known vulnerabilities:**\n\nThe scan of the example widget has not run yet.\n",
    "Open weaknesses: none\n\n- adds a check to the example widget\n",
    "Open weaknesses: n/a",
    "Open weaknesses: nothing",
    "## Open questions\n\n- the example widget\n",
    "The known weaknesses of the example widget were reviewed\n\n- adds a check\n",
    "The scan found 0 known vulnerabilities in the example widget.",
    "Unknown vulnerabilities: the scan of the example widget cannot see them.",
    "Open security holesaws: the example widget sizes",
]


def _response(body: object, status: int = 200) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(
        status=status,
        headers={
            "x-ratelimit-limit": "5000",
            "x-ratelimit-remaining": "4900",
            "x-ratelimit-used": "100",
            "x-ratelimit-reset": str(int(_NOW) + 3600),
            "x-ratelimit-resource": "core",
        },
        body={"value": body} if isinstance(body, list) else body,
    )


@dataclass
class _Github:
    private: bool | None = False
    sent: list[ModelGithubHttpRequest] = field(default_factory=list)

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        if request.method == "GET" and request.path == f"/repos/{_REPO}":
            if self.private is None:
                return _response({"message": "Not Found"}, 404)
            return _response({"private": self.private})
        if request.method == "GET" and "/comments" in request.path:
            return _response([])
        return _response({"id": 1, "html_url": "https://example.invalid/1"}, 201)

    def writes(self) -> list[ModelGithubHttpRequest]:
        return [r for r in self.sent if r.method != "GET"]


async def _write(
    github: _Github,
    operation: EnumRepoWriteOperation,
    key: str = "example-key-1",
    **fields: Any,
) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    handler = HandlerGithubRepoWriteEffect(
        github,
        config=ModelRepoWriteConfig(
            github_mode=EnumRepoWriteMode.DRY_RUN,
            github_mode_by_repository={_REPO: EnumRepoWriteMode.ENFORCE},
        ),
        runtime_claims_dir="",
        clock=lambda: _NOW,
    )
    return await handler.handle(
        ModelRepoWriteRequest(
            correlation_id=UUID("00000000-0000-4000-8000-000000000001"),
            operation=operation,
            repo=_REPO,
            idempotency_key=key,
            requested_by_lane="q-writer-0001",
            **fields,
        )
    )


async def _comment(
    github: _Github, body: str, key: str = "example-key-1"
) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    return await _write(
        github, EnumRepoWriteOperation.PR_COMMENT, key, pr_number=7, body=body
    )


def _check_fields(title: str, summary: str) -> dict[str, Any]:
    return {
        "name": "example-check",
        "head_sha": _HEAD,
        "status": "in_progress",
        "output": ModelCheckRunOutput(title=title, summary=summary),
    }


_PR_CREATE = {"head": "example-branch", "base": "dev"}
_PR_EDIT = {"pr_number": 7, "expected_head_sha": _HEAD}


@pytest.mark.parametrize("body", _REFUSED)
async def test_a_public_text_listing_open_weaknesses_is_not_written(body: str) -> None:
    github = _Github(private=False)

    result = await _comment(github, body)

    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.PUBLIC_TEXT_REFUSED
    assert github.writes() == []
    assert "widget" not in result.detail


@pytest.mark.parametrize("body", _PASSED)
async def test_control_an_ordinary_text_is_written_without_reading_the_repository(
    body: str,
) -> None:
    github = _Github(private=False)

    result = await _comment(github, body)

    assert isinstance(result, ModelRepoWriteCompleted)
    assert len(github.writes()) == 1
    assert f"/repos/{_REPO}" not in [r.path for r in github.sent]


async def test_control_a_private_repository_takes_the_text() -> None:
    github = _Github(private=True)

    result = await _comment(github, _LISTED)

    assert isinstance(result, ModelRepoWriteCompleted)
    assert len(github.writes()) == 1


async def test_a_repository_that_cannot_be_read_counts_as_public() -> None:
    github = _Github(private=None)

    result = await _comment(github, _LISTED)

    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.PUBLIC_TEXT_REFUSED
    assert github.writes() == []


# Every operation the contract reads, spelled here so that one taken out of the list is seen.
@pytest.mark.parametrize(
    ("operation", "fields"),
    [
        (
            EnumRepoWriteOperation.PR_CREATE,
            {**_PR_CREATE, "title": "Add a check", "body": _LISTED},
        ),
        (EnumRepoWriteOperation.PR_EDIT, {**_PR_EDIT, "body": _LISTED}),
        (EnumRepoWriteOperation.PR_COMMENT, {"pr_number": 7, "body": _LISTED}),
        (
            EnumRepoWriteOperation.PR_THREAD_REPLY,
            {"pr_number": 7, "thread_comment_id": 1, "body": _LISTED},
        ),
        (EnumRepoWriteOperation.PR_REVIEW_POST, {**_PR_EDIT, "body": _LISTED}),
        (
            EnumRepoWriteOperation.CHECK_RUN_CREATE,
            _check_fields("Example", _LISTED),
        ),
    ],
)
async def test_every_text_operation_refuses_the_listed_text(
    operation: EnumRepoWriteOperation, fields: dict[str, Any]
) -> None:
    github = _Github(private=False)

    result = await _write(github, operation, **fields)

    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.PUBLIC_TEXT_REFUSED
    assert github.writes() == []


_TITLE = "Open weaknesses: the example widget"


@pytest.mark.parametrize(
    ("operation", "fields", "where"),
    [
        (
            EnumRepoWriteOperation.PR_CREATE,
            {**_PR_CREATE, "title": _TITLE, "body": "Adds a check."},
            "title line 1 ",
        ),
        (
            EnumRepoWriteOperation.PR_EDIT,
            {**_PR_EDIT, "title": _TITLE},
            "title line 1 ",
        ),
        (
            EnumRepoWriteOperation.CHECK_RUN_CREATE,
            _check_fields(_TITLE, "Adds a check."),
            "output title line 1 ",
        ),
        (
            EnumRepoWriteOperation.CHECK_RUN_CREATE,
            _check_fields("Example", _LISTED),
            "output summary line 1 ",
        ),
    ],
)
async def test_each_text_field_is_read_on_its_own(
    operation: EnumRepoWriteOperation, fields: dict[str, Any], where: str
) -> None:
    github = _Github(private=False)

    result = await _write(github, operation, **fields)

    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.PUBLIC_TEXT_REFUSED
    assert result.detail.startswith(where)
    assert github.writes() == []


# The contract's words, spelled here so that one taken out of the contract is seen.
@pytest.mark.parametrize(
    "subject",
    [
        "weakness",
        "weaknesses",
        "vulnerability",
        "vulnerabilities",
        "security hole",
        "security holes",
        "security gap",
        "security gaps",
        "security flaw",
        "security flaws",
        "isolation gap",
        "isolation gaps",
    ],
)
async def test_each_declared_subject_is_looked_for(subject: str) -> None:
    github = _Github(private=False)

    result = await _comment(github, f"Open {subject}: the example widget")

    assert isinstance(result, ModelRepoWriteFailed)
    assert github.writes() == []


@pytest.mark.parametrize(
    "open_word",
    ["open", "known", "remaining", "unfixed", "unpatched", "unresolved"],
)
async def test_each_declared_open_word_is_looked_for(open_word: str) -> None:
    github = _Github(private=False)

    result = await _comment(github, f"{open_word} weaknesses: the example widget")

    assert isinstance(result, ModelRepoWriteFailed)
    assert github.writes() == []
