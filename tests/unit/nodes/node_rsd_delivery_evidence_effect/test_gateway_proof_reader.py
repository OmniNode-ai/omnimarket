# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only complete, ordered proof for the pinned PR reaches the gate."""

import pytest

from omnimarket.models.model_github_gateway_io import (
    MAX_LIST_LIMIT,
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelPrComment,
    ModelPrTextResult,
)
from omnimarket.models.model_pr_changed_paths import ModelPrChangedPathsResult
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_gateway_proof_read import (
    GatewayProofReader,
)

pytestmark = pytest.mark.unit

_REPO = "org/project"
_HEAD = "a" * 40
_SUBJECT = (_REPO, 9, "main", _HEAD)


def _comment(number: int) -> ModelPrComment:
    timestamp = f"2026-01-01T10:00:0{number}Z"
    return ModelPrComment(
        id=number,
        author=f"user{number}",
        created_at=timestamp,
        updated_at=timestamp,
        body=f"note {number}",
        body_truncated=False,
    )


_TEXT = ModelPrTextResult(
    repo=_REPO,
    pr_number=9,
    base_ref="main",
    head_sha=_HEAD,
    head_ref="feature",
    head_repo=_REPO,
    is_cross_repository=False,
    author="writer",
    title="Change",
    body="proof",
    body_truncated=False,
    state="OPEN",
    is_draft=False,
    merged=False,
    total_count=2,
    truncated=False,
    comments=[_comment(1), _comment(2)],
)
_PATHS = ModelPrChangedPathsResult(
    repo=_REPO,
    pr_number=9,
    base_ref="main",
    head_sha=_HEAD,
    base_sha="b" * 40,
    total_count=2,
    paths=("src/check.py", "tests/test_check.py"),
)


class _Gateway:
    def __init__(
        self, text: ModelPrTextResult = _TEXT, paths: ModelPrChangedPathsResult = _PATHS
    ) -> None:
        self.requests: list[ModelGithubGatewayRequest] = []
        self.text = text
        self.paths = paths

    def read(
        self, request: ModelGithubGatewayRequest
    ) -> ModelPrTextResult | ModelPrChangedPathsResult:
        self.requests.append(request)
        if request.operation == EnumGithubGatewayOperation.PR_TEXT:
            return self.text
        assert request.operation == EnumGithubGatewayOperation.PR_CHANGED_PATHS
        return self.paths


def test_reads_complete_text_then_pinned_paths() -> None:
    gateway = _Gateway()
    proof = GatewayProofReader(gateway).read(*_SUBJECT)
    assert proof is not None
    assert proof.author == "writer"
    assert proof.body == "proof"
    assert proof.is_cross_repository is False
    assert [(c.author, c.body) for c in proof.comments] == [
        ("user1", "note 1"),
        ("user2", "note 2"),
    ]
    assert proof.files == _PATHS.paths
    text, paths = gateway.requests
    assert text.repo == paths.repo == _REPO
    assert text.pr_number == paths.pr_number == 9
    assert text.limit == MAX_LIST_LIMIT
    assert paths.branch == "main"
    assert paths.head_sha == _HEAD


@pytest.mark.parametrize(
    "change",
    [
        {"repo": "org/other"},
        {"pr_number": 10},
        {"base_ref": "other"},
        {"head_sha": "c" * 40},
    ],
)
def test_wrong_subject_on_either_read(change: dict[str, str | int]) -> None:
    gateway = _Gateway(text=_TEXT.model_copy(update=change))
    assert GatewayProofReader(gateway).read(*_SUBJECT) is None
    assert len(gateway.requests) == 1
    gateway = _Gateway(paths=_PATHS.model_copy(update=change))
    assert GatewayProofReader(gateway).read(*_SUBJECT) is None
    assert len(gateway.requests) == 2


@pytest.mark.parametrize(
    "change",
    [
        {"total_count": None},
        {"total_count": 1},
        {"total_count": 3},
        {"truncated": True},
        {"body_truncated": True},
        {"author": " "},
        {"is_cross_repository": None},
        {"head_repo": "fork/project"},
        {"comments": [_comment(2), _comment(1)]},
        {"comments": [_comment(1), _comment(1)]},
        {
            "comments": [
                _comment(1),
                _comment(2).model_copy(update={"body_truncated": True}),
            ]
        },
        {
            "comments": [
                _comment(1),
                _comment(2).model_copy(update={"created_at": "2026-01-01T10:00:02"}),
            ]
        },
        {
            "comments": [
                _comment(1),
                _comment(2).model_copy(update={"created_at": "invalid"}),
            ]
        },
        {"comments": [_comment(1), _comment(2).model_copy(update={"author": " "})]},
    ],
)
def test_unusable_text_stops_before_paths(change: dict[str, object]) -> None:
    gateway = _Gateway(text=_TEXT.model_copy(update=change))
    assert GatewayProofReader(gateway).read(*_SUBJECT) is None
    assert len(gateway.requests) == 1


@pytest.mark.parametrize(
    "paths",
    [
        ModelPrChangedPathsResult(
            repo=_REPO,
            pr_number=9,
            base_ref="main",
            head_sha=_HEAD,
            refusal="paths_incomplete",
        ),
        ModelPrChangedPathsResult(
            repo=_REPO,
            pr_number=9,
            base_ref="main",
            head_sha=_HEAD,
            base_sha="b" * 40,
            total_count=0,
        ),
    ],
)
def test_refused_or_empty_paths_never_supply_proof(
    paths: ModelPrChangedPathsResult,
) -> None:
    assert GatewayProofReader(_Gateway(paths=paths)).read(*_SUBJECT) is None
