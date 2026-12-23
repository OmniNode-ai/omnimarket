# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""runner_group_member_add and runner_group_member_list on a recorded fake transport (OMN-28147).

The write node moves one named self-hosted runner into a runner group and reads the group's
members back, each only for what its overlay names. The answers below have the shape GitHub's
REST reference gives for "list self-hosted runners in a group for an organization" (200) and
"add a self-hosted runner to a group for an organization" (204, no body). They were not
captured from a live organization. Organization, runner and group names are test-local.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers.handler_github_repo_write import (
    HandlerGithubRepoWriteEffect,
    planned_requests,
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
from omnimarket.nodes.node_github_repo_write_effect.overlay import (
    ModelPrLabelOverlay,
    ModelRepoWriteOverlay,
    ModelRunnerGroupEntry,
    ModelRunnerGroupMoveEntry,
    ModelRunnerGroupMoveOverlay,
    ModelRunnerGroupReadOverlay,
)

pytestmark = pytest.mark.unit

_ORG = "example-org"
_REPO = f"{_ORG}/example-repo"
_GROUP = 3
_RUNNER = "example-runner-1"
_OTHER = "example-runner-2"
_RUNNER_ID = 23
_KEY = "runner-group-member-key-0001"
_CORRELATION = UUID("00000000-0000-4000-8000-000000000027")
_NOW = 1_791_000_000.0

_RUNNERS_REQUEST = ModelGithubHttpRequest(
    method="GET", path=f"/orgs/{_ORG}/actions/runners?per_page=100&page=1"
)


def _members_request(page: int = 1) -> ModelGithubHttpRequest:
    return ModelGithubHttpRequest(
        method="GET",
        path=f"/orgs/{_ORG}/actions/runner-groups/{_GROUP}/runners?per_page=100&page={page}",
    )


_PUT_REQUEST = ModelGithubHttpRequest(
    method="PUT",
    path=f"/orgs/{_ORG}/actions/runner-groups/{_GROUP}/runners/{_RUNNER_ID}",
)


def _headers() -> dict[str, str]:
    return {
        "x-ratelimit-limit": "5000",
        "x-ratelimit-remaining": "4900",
        "x-ratelimit-used": "100",
        "x-ratelimit-reset": str(int(_NOW) + 3600),
        "x-ratelimit-resource": "core",
    }


def _ok(body: dict[str, Any]) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(status=200, headers=_headers(), body=body)


def _no_content() -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(status=204, headers=_headers(), body=None)


def _runner(runner_id: int, name: str) -> dict[str, Any]:
    return {
        "id": runner_id,
        "name": name,
        "os": "linux",
        "status": "online",
        "busy": False,
        "labels": [{"id": 5, "name": "self-hosted", "type": "read-only"}],
    }


def _listing(*runners: dict[str, Any]) -> ModelGithubHttpResponse:
    return _ok({"total_count": len(runners), "runners": list(runners)})


@dataclass
class _Fake:
    """A transport that answers a strict, ordered list of exchanges."""

    script: list[tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]]
    sent: list[ModelGithubHttpRequest] = field(default_factory=list)

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        assert self.script, f"unexpected request {request.method} {request.path}"
        expected, response = self.script.pop(0)
        assert request == expected
        self.sent.append(request)
        return response


class _NoClaims:
    def active_claim(self, *, claims_dir: str, pr_key: str, now: str) -> None:
        return None


def _overlay(*, moves: bool = True, reads: bool = True) -> ModelRepoWriteOverlay:
    return ModelRepoWriteOverlay(
        pr_label=ModelPrLabelOverlay(allowed_labels=("lab:ready",)),
        runner_group_moves=(
            ModelRunnerGroupMoveOverlay(
                entries=(
                    ModelRunnerGroupMoveEntry(
                        organization=_ORG, group_id=_GROUP, name=_RUNNER
                    ),
                )
            )
            if moves
            else None
        ),
        runner_group_reads=(
            ModelRunnerGroupReadOverlay(
                entries=(ModelRunnerGroupEntry(organization=_ORG, group_id=_GROUP),)
            )
            if reads
            else None
        ),
    )


def _handler(
    fake: _Fake, overlay: ModelRepoWriteOverlay
) -> HandlerGithubRepoWriteEffect:
    return HandlerGithubRepoWriteEffect(
        fake,
        claim_lookup=_NoClaims(),
        runtime_claims_dir="",
        config=ModelRepoWriteConfig(
            github_mode=EnumRepoWriteMode.DRY_RUN,
            github_mode_by_repository={_REPO: EnumRepoWriteMode.ENFORCE},
        ),
        clock=lambda: _NOW,
        overlay=overlay,
    )


def _request(operation: str, **kw: object) -> ModelRepoWriteRequest:
    fields: dict[str, object] = {
        "correlation_id": _CORRELATION,
        "operation": operation,
        "repo": _REPO,
        "idempotency_key": _KEY,
        "requested_by_lane": "mover-lane",
        "runner_group_id": _GROUP,
        **kw,
    }
    if operation == "runner_group_member_add":
        fields.setdefault("runner_name", _RUNNER)
    return ModelRepoWriteRequest.model_validate(fields)


async def test_runner_group_member_add_moves_the_runner_and_reads_members_back() -> (
    None
):
    fake = _Fake(
        [
            (_RUNNERS_REQUEST, _listing(_runner(_RUNNER_ID, _RUNNER))),
            (_members_request(), _listing()),
            (_PUT_REQUEST, _no_content()),
            (_members_request(), _listing(_runner(_RUNNER_ID, _RUNNER))),
        ]
    )
    result = await _handler(fake, _overlay()).handle(
        _request("runner_group_member_add")
    )
    assert isinstance(result, ModelRepoWriteCompleted), result
    assert result.runner_name == _RUNNER
    assert result.runner_moved is True
    assert result.replayed is False
    assert [m.name for m in result.runner_group_members or ()] == [_RUNNER]
    assert not fake.script


async def test_runner_group_member_add_of_a_member_sends_no_put() -> None:
    fake = _Fake(
        [
            (_RUNNERS_REQUEST, _listing(_runner(_RUNNER_ID, _RUNNER))),
            (_members_request(), _listing(_runner(_RUNNER_ID, _RUNNER))),
        ]
    )
    result = await _handler(fake, _overlay()).handle(
        _request("runner_group_member_add")
    )
    assert isinstance(result, ModelRepoWriteCompleted), result
    assert (result.replayed, result.runner_moved) == (True, False)
    assert [r.method for r in fake.sent] == ["GET", "GET"]


async def test_runner_group_member_add_refuses_when_the_read_back_lacks_it() -> None:
    fake = _Fake(
        [
            (_RUNNERS_REQUEST, _listing(_runner(_RUNNER_ID, _RUNNER))),
            (_members_request(), _listing()),
            (_PUT_REQUEST, _no_content()),
            (_members_request(), _listing()),
        ]
    )
    result = await _handler(fake, _overlay()).handle(
        _request("runner_group_member_add")
    )
    assert isinstance(result, ModelRepoWriteFailed), result
    assert result.reason is EnumRepoWriteRefusal.GITHUB_REFUSED


async def test_runner_group_member_add_of_an_unregistered_runner_sends_no_put() -> None:
    fake = _Fake([(_RUNNERS_REQUEST, _listing(_runner(24, _OTHER)))])
    result = await _handler(fake, _overlay()).handle(
        _request("runner_group_member_add")
    )
    assert isinstance(result, ModelRepoWriteFailed), result
    assert result.reason is EnumRepoWriteRefusal.NOT_FOUND
    assert [r.method for r in fake.sent] == ["GET"]


@pytest.mark.parametrize(
    ("over", "moves"),
    [
        ({"runner_name": _OTHER}, True),
        ({"runner_group_id": 9}, True),
        ({"repo": "other-org/example-repo"}, True),
        ({}, False),
    ],
)
async def test_runner_group_member_add_outside_the_overlay_sends_nothing(
    over: dict[str, object], moves: bool
) -> None:
    fake = _Fake([])
    result = await _handler(fake, _overlay(moves=moves)).handle(
        _request("runner_group_member_add", **over)
    )
    assert isinstance(result, ModelRepoWriteFailed), result
    assert result.reason is EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED
    assert fake.sent == []


async def test_runner_group_member_list_pages_the_members() -> None:
    first = [_runner(100 + i, f"example-member-{i}") for i in range(100)]
    fake = _Fake(
        [
            (_members_request(1), _listing(*first)),
            (_members_request(2), _listing(_runner(_RUNNER_ID, _RUNNER))),
        ]
    )
    result = await _handler(fake, _overlay()).handle(
        _request("runner_group_member_list")
    )
    assert isinstance(result, ModelRepoWriteCompleted), result
    members = result.runner_group_members or ()
    assert len(members) == 101
    assert members[-1].name == _RUNNER
    assert members[-1].labels == ("self-hosted",)


@pytest.mark.parametrize(
    ("over", "reads"),
    [
        ({"runner_group_id": 9}, True),
        ({"repo": "other-org/example-repo"}, True),
        ({}, False),
    ],
)
async def test_runner_group_member_list_outside_the_overlay_sends_nothing(
    over: dict[str, object], reads: bool
) -> None:
    fake = _Fake([])
    result = await _handler(fake, _overlay(reads=reads)).handle(
        _request("runner_group_member_list", **over)
    )
    assert isinstance(result, ModelRepoWriteFailed), result
    assert result.reason is EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED
    assert fake.sent == []


def test_runner_group_member_add_requires_the_runner_and_the_group() -> None:
    with pytest.raises(ValidationError):
        _request("runner_group_member_add", runner_name=None)
    with pytest.raises(ValidationError):
        _request("runner_group_member_add", runner_group_id=None)
    with pytest.raises(ValidationError):
        _request("runner_group_member_list", runner_group_id=None)


def test_runner_group_member_operations_plan_their_reads() -> None:
    add = planned_requests(_request("runner_group_member_add"))
    assert add == (_RUNNERS_REQUEST, _members_request())
    assert planned_requests(_request("runner_group_member_list")) == (
        _members_request(),
    )
    assert EnumRepoWriteOperation("runner_group_member_add")
