# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28340 AC11: a lane's change opens as a draft, and marking ready needs the declared right.

The handler runs on a recorded fake transport with the node's shipped contract, so the right that is judged is
the declared one. The automation that opens a version change keeps the draft state it asks for.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

import pytest

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.handlers.scm import scm_cli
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
from tests.unit.handlers.scm.test_onex_scm_command import FakeBus, _install, _run

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omnibase_spi"
_HEAD = "a" * 40
_NOW = 1_791_000_000.0
_LANE = "q-writer-0001"
_AUTOMATION = "receipt-gate-pin-advance"
_HOLDERS = ("orchestrator-0001-swarm", "rsd-takeover-0001", "landing-ready-limit")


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
    """Answers each request by its method and records what was sent."""

    draft: bool = True
    sent: list[ModelGithubHttpRequest] = field(default_factory=list)

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        pr = {
            "number": 7,
            "node_id": "PR_node",
            "state": "open",
            "title": "t",
            "body": "b",
            "draft": self.draft,
            "html_url": f"https://github.com/{_REPO}/pull/7",
            "head": {"ref": "h", "sha": _HEAD},
            "base": {"ref": "dev"},
        }
        if request.method == "GET" and "/contents/" in request.path:
            return _response({"message": "Not Found"}, 404)
        if request.method == "GET" and "head=" in request.path:
            return _response([])
        if request.path == "/graphql":
            return _response({"data": {}})
        return _response(pr, 201 if request.method == "POST" else 200)

    def mutations(self) -> list[ModelGithubHttpRequest]:
        return [r for r in self.sent if r.method != "GET"]

    def opened_draft(self) -> object:
        (create,) = [r for r in self.mutations() if r.path.endswith("/pulls")]
        assert create.body is not None
        return create.body["draft"]


def _handler(github: _Github) -> HandlerGithubRepoWriteEffect:
    return HandlerGithubRepoWriteEffect(
        github,
        config=ModelRepoWriteConfig(
            github_mode=EnumRepoWriteMode.DRY_RUN,
            github_mode_by_repository={_REPO: EnumRepoWriteMode.ENFORCE},
        ),
        runtime_claims_dir="",
        clock=lambda: _NOW,
    )


def _request(
    operation: EnumRepoWriteOperation, lane: str, **more: object
) -> ModelRepoWriteRequest:
    if operation is EnumRepoWriteOperation.PR_CREATE:
        more = {"title": "t", "head": "h", "base": "dev", **more}
    else:
        more = {"pr_number": 7, "expected_head_sha": _HEAD, **more}
    return ModelRepoWriteRequest.model_validate(
        {
            "correlation_id": UUID("00000000-0000-4000-8000-000000028340"),
            "operation": operation,
            "repo": _REPO,
            "idempotency_key": f"omn28340-{operation.value}-{lane}",
            "requested_by_lane": lane,
            **more,
        }
    )


@pytest.mark.parametrize("lane", [_LANE, *_HOLDERS])
@pytest.mark.parametrize("asked", [None, False, True])
async def test_a_lanes_change_is_a_draft_whatever_it_asked(
    lane: str, asked: bool | None
) -> None:
    github = _Github()
    result = await _handler(github).handle(
        _request(EnumRepoWriteOperation.PR_CREATE, lane, draft=asked)
    )
    assert isinstance(result, ModelRepoWriteCompleted)
    assert github.opened_draft() is True
    said = any("opened as a draft" in note for note in result.notes)
    assert said is (asked is False)


@pytest.mark.parametrize(
    ("asked", "opened"), [(False, False), (None, False), (True, True)]
)
async def test_an_automations_version_change_opens_as_it_asked(
    asked: bool | None, opened: bool
) -> None:
    github = _Github()
    result = await _handler(github).handle(
        _request(EnumRepoWriteOperation.PR_CREATE, _AUTOMATION, draft=asked)
    )
    assert isinstance(result, ModelRepoWriteCompleted)
    assert github.opened_draft() is opened
    assert not any("opened as a draft" in note for note in result.notes)


@pytest.mark.parametrize(
    "lane",
    [
        _LANE,
        _AUTOMATION,
        "q-orchestrator-helper",
        "q-rsd-takeover-helper",
        "rsd-takeover",
        "landing-ready-limit-2",
    ],
)
@pytest.mark.parametrize(
    ("operation", "more"),
    [
        (EnumRepoWriteOperation.PR_READY, {}),
        (EnumRepoWriteOperation.PR_EDIT, {"draft": False}),
        (EnumRepoWriteOperation.PR_EDIT, {"draft": False, "title": "new"}),
    ],
)
async def test_marking_ready_without_the_right_is_refused_before_any_call(
    lane: str, operation: EnumRepoWriteOperation, more: dict[str, object]
) -> None:
    github = _Github()
    result = await _handler(github).handle(_request(operation, lane, **more))
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.READY_NOT_ALLOWED
    assert lane in result.detail
    assert github.sent == []


@pytest.mark.parametrize("operation", ["pr_ready", "pr_edit"])
async def test_a_dry_run_is_refused_without_the_right_too(operation: str) -> None:
    more: dict[str, object] = {"dry_run": True}
    if operation == "pr_edit":
        more["draft"] = False
    result = await _handler(_Github()).handle(
        _request(EnumRepoWriteOperation(operation), _LANE, **more)
    )
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.READY_NOT_ALLOWED


@pytest.mark.parametrize("lane", _HOLDERS)
@pytest.mark.parametrize(
    ("operation", "more"),
    [
        (EnumRepoWriteOperation.PR_READY, {}),
        (EnumRepoWriteOperation.PR_EDIT, {"draft": False}),
    ],
)
async def test_a_holder_of_the_right_marks_ready(
    lane: str, operation: EnumRepoWriteOperation, more: dict[str, object]
) -> None:
    github = _Github(draft=True)
    result = await _handler(github).handle(_request(operation, lane, **more))
    assert isinstance(result, ModelRepoWriteCompleted)
    assert [r.path for r in github.mutations()] == ["/graphql"]


@pytest.mark.parametrize("more", [{"draft": True}, {"title": "new"}])
async def test_other_edits_need_no_right(more: dict[str, object]) -> None:
    github = _Github(draft=False)
    result = await _handler(github).handle(
        _request(EnumRepoWriteOperation.PR_EDIT, _LANE, **more)
    )
    assert isinstance(result, ModelRepoWriteCompleted)
    assert github.mutations()


@pytest.mark.parametrize(("lane", "planned"), [(_LANE, True), (_AUTOMATION, False)])
async def test_a_dry_run_plans_the_draft_state_it_would_send(
    lane: str, planned: bool
) -> None:
    result = await _handler(_Github()).handle(
        _request(EnumRepoWriteOperation.PR_CREATE, lane, draft=False, dry_run=True)
    )
    assert isinstance(result, ModelRepoWriteCompleted)
    (create,) = [r for r in result.requests if r.path.endswith("/pulls") and r.body]
    assert create.body is not None
    assert create.body["draft"] is planned


@pytest.mark.parametrize(
    ("flag", "sent"), [([], True), (["--no-draft"], False), (["--draft"], True)]
)
def test_the_command_opens_a_draft_unless_asked_and_never_labels_it_to_come_back(
    monkeypatch: pytest.MonkeyPatch, flag: list[str], sent: bool
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    monkeypatch.setattr(scm_cli, "refuse_or_continue", lambda **_: None)

    result = _run(
        [
            "pr-create",
            _REPO,
            "--head",
            "h",
            "--base",
            "dev",
            "--title",
            "t",
            "--body",
            "b",
            "--lane",
            _LANE,
            *flag,
        ]
    )

    assert result.exit_code == 0, result.output
    assert len(bus.published) == 1
    assert bus.published[0][1]["payload"]["draft"] is sent
