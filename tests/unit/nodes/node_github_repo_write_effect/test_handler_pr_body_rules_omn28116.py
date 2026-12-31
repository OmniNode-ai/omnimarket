# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""pr_create and pr_edit hold a title and body to two rules (OMN-28116 AC54).

A body closes a ticket only when the change delivers every unticked criterion; a public
repository's title and body name no lab host. Each rule has a planted fault and a passing
case, on the node's recorded transport: a write that should not happen has no recorded
exchange, so sending it fails the test.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass

import pytest

from omnimarket.github_landing.github_landing_requests import (
    create_pull_request_request,
    edit_pull_request_request,
    open_pulls_for_head_request,
    pull_request_request,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers import (
    handler_github_repo_write as write,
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
from omnimarket.nodes.node_public_boundary_check_compute.models.model_public_boundary import (
    LAB_HOSTS,
)

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omnibase_spi"
_HEAD_BRANCH = "omn-1-scratch"
_SHA = "4ceedeafeb4040c987883d96c20e745ad5eed6e1"
_NOW = 1_791_000_000.0
# Taken from the list the node judges with, so this file spells no host name.
_HOST = LAB_HOSTS[0]
_DESCRIPTION = "- [ ] AC1: the first\n- [ ] AC2: the second\n- [x] AC3: already shown\n"


@dataclass
class _Issue:
    identifier: str
    description: str


class _Tracker:
    def __init__(self, description: str | None) -> None:
        self.description = description

    async def get_issue(self, issue_id: str) -> _Issue:
        if self.description is None:
            raise KeyError(issue_id)
        return _Issue(issue_id, self.description)

    async def close(self) -> None:
        return None


class _Recorded:
    def __init__(
        self, *exchanges: tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]
    ) -> None:
        self.exchanges = list(exchanges)
        self.sent: list[ModelGithubHttpRequest] = []

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        assert self.exchanges, f"no recorded exchange left for {request!r}"
        expected, response = self.exchanges.pop(0)
        assert request == expected, f"sent {request!r}, recorded {expected!r}"
        return response


class _NoClaims:
    def active_claim(self, *, claims_dir: str, pr_key: str, now: str) -> None:
        return None


def _ok(body: dict[str, object] | None, status: int = 200) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(status=status, headers={}, body=body)


def _get(path: str) -> ModelGithubHttpRequest:
    return ModelGithubHttpRequest(method="GET", path=path)


def _contract(
    delivers: str, ref: str = _HEAD_BRANCH
) -> tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]:
    content = base64.b64encode(f"delivers: [{delivers}]\n".encode()).decode()
    return (
        _get(f"/repos/{_REPO}/contents/contracts/OMN-1.yaml?ref={ref}"),
        _ok({"type": "file", "encoding": "base64", "content": content}),
    )


def _before_create() -> list[tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]]:
    return [
        (open_pulls_for_head_request(_REPO, _HEAD_BRANCH), _ok({"value": []})),
        (
            _get(
                f"/repos/{_REPO}/contents/.github/workflows/call-repo-evidence-gate.yml?ref=dev"
            ),
            _ok({"message": "Not Found"}, status=404),
        ),
    ]


def _create(body: str) -> tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]:
    return (
        create_pull_request_request(
            _REPO, title="t", head=_HEAD_BRANCH, base="dev", body=body, draft=True
        ),
        _ok({"number": 7, "head": {"sha": _SHA}}, status=201),
    )


def _visibility(
    private: bool,
) -> tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]:
    return (_get(f"/repos/{_REPO}"), _ok({"private": private}))


@pytest.fixture
def ticket(monkeypatch: pytest.MonkeyPatch) -> _Tracker:
    """The tracker the node reads; a test sets ``description`` (None: unreadable)."""
    tracker = _Tracker(_DESCRIPTION)

    async def build(contract_path: object) -> _Tracker:
        return tracker

    monkeypatch.setattr(write, "linear_project_tracker", build)
    return tracker


async def _run(
    transport: _Recorded, operation: EnumRepoWriteOperation, **fields: object
) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    handler = write.HandlerGithubRepoWriteEffect(
        transport,
        claim_lookup=_NoClaims(),
        runtime_claims_dir="",
        config=ModelRepoWriteConfig(
            github_mode=EnumRepoWriteMode.DRY_RUN,
            github_mode_by_repository={_REPO: EnumRepoWriteMode.ENFORCE},
        ),
        clock=lambda: _NOW,
    )
    return await handler.handle(
        ModelRepoWriteRequest.model_validate(
            {
                "correlation_id": "00000000-0000-4000-8000-000000028116",
                "operation": operation,
                "repo": _REPO,
                "idempotency_key": "omn28116",
                "requested_by_lane": "q-prtext28116",
                **fields,
            }
        )
    )


async def _open(
    transport: _Recorded, body: str
) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    return await _run(
        transport,
        EnumRepoWriteOperation.PR_CREATE,
        title="t",
        head=_HEAD_BRANCH,
        base="dev",
        body=body,
    )


async def test_closes_with_an_open_criterion_is_refused_before_the_create(
    ticket: _Tracker,
) -> None:
    transport = _Recorded(*_before_create(), _contract("AC1"))
    result = await _open(transport, "Change.\n\nCloses OMN-1\n")
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.CLOSES_WITH_OPEN_CRITERION
    assert "AC2" in result.detail
    assert "Refs OMN-1" in result.detail
    assert all(request.method == "GET" for request in transport.sent)


async def test_closes_is_published_when_the_change_delivers_every_open_criterion(
    ticket: _Tracker,
) -> None:
    body = "Change.\n\nCloses OMN-1\n"
    transport = _Recorded(*_before_create(), _contract("AC1, AC2"), _create(body))
    assert isinstance(await _open(transport, body), ModelRepoWriteCompleted)


async def test_refs_and_a_quoted_closing_line_are_published_without_a_ticket_read(
    ticket: _Tracker,
) -> None:
    body = "Refs OMN-1\n\nThe old line was `Closes OMN-1`.\n"
    transport = _Recorded(*_before_create(), _create(body))
    ticket.description = None
    result = await _open(transport, body)
    assert isinstance(result, ModelRepoWriteCompleted)


async def test_closes_with_an_unreadable_ticket_is_refused(ticket: _Tracker) -> None:
    transport = _Recorded(*_before_create(), _contract("AC1"))
    ticket.description = None
    result = await _open(transport, "Closes OMN-1")
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.CLOSES_WITH_OPEN_CRITERION
    assert "could not be read" in result.detail


async def test_a_lab_host_name_in_a_public_body_is_refused_before_the_create(
    ticket: _Tracker,
) -> None:
    transport = _Recorded(*_before_create(), _visibility(private=False))
    result = await _open(
        transport, f"Refs OMN-1\n\nLab: host={_HOST} observed=1 passed"
    )
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.PUBLIC_HOST_NAME
    assert _HOST in result.detail


@pytest.mark.parametrize(
    ("body", "reads"),
    [
        ("Refs OMN-1\n\nLab: host=lab observed=1 passed", []),
        (
            f"Refs OMN-1\n\nLab: host={_HOST} observed=1 passed",
            [_visibility(private=True)],
        ),
    ],
    ids=["public-repo-role-only", "private-repo-host-name"],
)
async def test_a_body_that_may_be_published_is(
    body: str,
    reads: list[tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]],
    ticket: _Tracker,
) -> None:
    transport = _Recorded(*_before_create(), *reads, _create(body))
    assert isinstance(await _open(transport, body), ModelRepoWriteCompleted)


def _open_pr() -> tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]:
    return (
        pull_request_request(_REPO, 7),
        _ok(
            {
                "number": 7,
                "node_id": "PR_x",
                "title": "t",
                "body": "Refs OMN-1",
                "draft": True,
                "head": {"sha": _SHA},
                "base": {"ref": "dev"},
            }
        ),
    )


async def _edit(
    transport: _Recorded, **fields: object
) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    return await _run(
        transport,
        EnumRepoWriteOperation.PR_EDIT,
        pr_number=7,
        expected_head_sha=_SHA,
        **fields,
    )


async def test_an_edit_that_adds_closes_with_an_open_criterion_writes_nothing(
    ticket: _Tracker,
) -> None:
    transport = _Recorded(_open_pr(), _contract("AC1", ref=_SHA))
    result = await _edit(transport, body="Closes OMN-1")
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.CLOSES_WITH_OPEN_CRITERION


async def test_an_edit_that_puts_a_host_name_in_a_public_title_writes_nothing(
    ticket: _Tracker,
) -> None:
    transport = _Recorded(_open_pr(), _visibility(private=False))
    result = await _edit(transport, title=f"fix: the {_HOST} probe")
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.PUBLIC_HOST_NAME


async def test_an_edit_with_refs_and_no_host_name_is_written(ticket: _Tracker) -> None:
    body = "Refs OMN-1\n\nLab: host=lab observed=1 passed"
    transport = _Recorded(
        _open_pr(), (edit_pull_request_request(_REPO, 7, {"body": body}), _ok({}))
    )
    assert isinstance(await _edit(transport, body=body), ModelRepoWriteCompleted)


@pytest.mark.parametrize(
    ("body", "closed"),
    [
        ("Closes OMN-1", ("OMN-1",)),
        ("fixes: OMN-2", ("OMN-2",)),
        ("**Resolves** nothing; Refs OMN-3", ()),
        ("```\nCloses OMN-4\n```", ()),
        ("fix(OMN-5): a title form", ()),
    ],
)
def test_which_tickets_a_body_closes(body: str, closed: tuple[str, ...]) -> None:
    assert write.closing_tickets(body) == closed


def test_which_words_name_a_lab_host() -> None:
    first, second = LAB_HOSTS[:2]
    text = f"on {first}, {second}.local and {first} again"
    assert write.lab_hosts_named(text) == (first, second)
    assert write.lab_hosts_named("a lab host, h264 video, an <h2> heading") == ()
