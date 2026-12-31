# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""pr_create and pr_edit hold a title and body to two rules (OMN-28116 AC54).

A body closes a ticket only when every criterion box of the ticket is ticked; a public
repository's title and body name no lab host of the declared host table. Each rule has a planted fault and a passing
case, on the node's recorded transport: a write that should not happen has no recorded
exchange, so sending it fails the test.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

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
from omnimarket.models.lab_host_names import LAB_HOSTS
from omnimarket.nodes.node_cloud_session_placement_effect.handlers.cloud_session import (
    cloud_bot_pr_text,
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

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omnibase_spi"
_HEAD_BRANCH = "omn-1-scratch"
_SHA = "4ceedeafeb4040c987883d96c20e745ad5eed6e1"
_NOW = 1_791_000_000.0
# Invented names: the node reads them from the host table, so none is a real host.
_HOST = "kiln901"
_HOSTNAME = "kiln-native"
_UNDECLARED_SHAPE = "h" + "999"
_DESCRIPTION = "- [ ] AC1: the first\n- [ ] AC2: the second\n- [x] AC3: already shown\n"
_ALL_TICKED = "- [x] AC1: the first\n- [X] **AC2:** the second\n"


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


@pytest.fixture(autouse=True)
def host_table(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    table = tmp_path / "lab_hosts.yaml"
    table.write_text(
        f"hosts:\n  - name: {_HOST}\n    target: user@192.0.2.1\n"
        f"    hostnames: [{_HOSTNAME}]\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
    return table


@pytest.fixture
def ticket(monkeypatch: pytest.MonkeyPatch) -> _Tracker:
    """The tracker the node reads; a test sets ``description`` (None: unreadable)."""
    tracker = _Tracker(_DESCRIPTION)

    async def build() -> _Tracker:
        return tracker

    monkeypatch.setattr(write, "_ticket_tracker", build)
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


async def _refused(
    transport: _Recorded, body: str, reason: EnumRepoWriteRefusal
) -> ModelRepoWriteFailed:
    result = await _open(transport, body)
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is reason
    assert all(request.method == "GET" for request in transport.sent)
    return result


@pytest.mark.parametrize(
    "description",
    [
        _DESCRIPTION,
        "- [x] AC1: shown\n- [ ] **AC2:** bold label\n",
        "- [x] AC1: shown\n- [ ] AC2 -- dashed label\n",
        "- [x] AC1: shown\n- [ ] AC2. dotted label\n",
        "- [x] AC1: shown\n* [ ] AC2 (live): with a note\n",
        "- [x] AC1: shown\n- [ ] no label at all\n",
        "- [x] AC1: shown\n  1. [ ] numbered and nested\n",
        "- [x] AC1: shown\n- [] empty box\n",
        "- [x] AC1: shown\n- [-] neither ticked nor empty\n",
        "AC1: a criterion without any box\n",
        "",
    ],
)
async def test_closes_is_refused_unless_every_box_is_ticked(
    description: str, ticket: _Tracker
) -> None:
    ticket.description = description
    transport = _Recorded(*_before_create())
    result = await _refused(
        transport,
        "Change.\n\nCloses OMN-1\n",
        EnumRepoWriteRefusal.CLOSES_WITH_OPEN_CRITERION,
    )
    assert "Refs OMN-1" in result.detail


async def test_closes_is_published_when_every_box_is_ticked(ticket: _Tracker) -> None:
    ticket.description = _ALL_TICKED
    body = "Change.\n\nCloses OMN-1\n"
    transport = _Recorded(*_before_create(), _create(body))
    result = await _open(transport, body)
    assert isinstance(result, ModelRepoWriteCompleted)


async def test_refs_is_published_without_a_ticket_read(ticket: _Tracker) -> None:
    body = "Refs OMN-1\n"
    transport = _Recorded(*_before_create(), _create(body))
    ticket.description = None
    result = await _open(transport, body)
    assert isinstance(result, ModelRepoWriteCompleted)


async def test_the_cloud_runners_own_create_passes_over_an_open_criterion(
    ticket: _Tracker,
) -> None:
    title, body = cloud_bot_pr_text(
        "OMN-1",
        "lane-a",
        "https://claude.ai/code/session_01Scratch",
        "account-a",
        "run-a",
        "claude/first",
        {"status": "idle", "detail": "pushed"},
    )
    request = create_pull_request_request(
        _REPO, title=title, head=_HEAD_BRANCH, base="dev", body=body, draft=True
    )
    transport = _Recorded(
        *_before_create(),
        (request, _ok({"number": 7, "head": {"sha": _SHA}}, status=201)),
    )
    result = await _run(
        transport,
        EnumRepoWriteOperation.PR_CREATE,
        title=title,
        head=_HEAD_BRANCH,
        base="dev",
        body=body,
    )
    assert isinstance(result, ModelRepoWriteCompleted)


async def test_the_story_logs_own_create_passes_over_an_open_criterion(
    ticket: _Tracker, tmp_path: Path
) -> None:
    """The story log's own create passes over an open criterion."""
    import subprocess

    from omnimarket.nodes.node_lab_story_log_effect.publish import publish_story_log

    recorded: list[list[str]] = []

    def run(args: list[str], cwd: Path | None) -> subprocess.CompletedProcess[str]:
        if args[0] == "onex":
            recorded.append(list(args))
        if "show" in args:
            return subprocess.CompletedProcess(
                args=args, returncode=1, stdout="", stderr=""
            )
        if "symbolic-ref" in args:
            return subprocess.CompletedProcess(
                args=args, returncode=0, stdout="origin/main", stderr=""
            )
        return subprocess.CompletedProcess(
            args=args, returncode=0, stdout="", stderr=""
        )

    publish_story_log(
        clone=tmp_path,
        repository=_REPO,
        worktree_root=tmp_path / "wt",
        label="2026-W42",
        markdown="# log\n",
        summary="Weekly log.",
        run=run,
    )
    assert len(recorded) == 1
    call = recorded[0]
    title = call[call.index("--title") + 1]
    body = Path(call[call.index("--body-file") + 1]).read_text()
    request = create_pull_request_request(
        _REPO, title=title, head=_HEAD_BRANCH, base="dev", body=body, draft=True
    )
    transport = _Recorded(
        *_before_create(),
        (request, _ok({"number": 7, "head": {"sha": _SHA}}, status=201)),
    )
    result = await _run(
        transport,
        EnumRepoWriteOperation.PR_CREATE,
        title=title,
        head=_HEAD_BRANCH,
        base="dev",
        body=body,
    )
    assert isinstance(result, ModelRepoWriteCompleted)


async def test_closes_with_an_unreadable_ticket_is_refused(ticket: _Tracker) -> None:
    ticket.description = None
    result = await _refused(
        _Recorded(*_before_create()),
        "Closes OMN-1",
        EnumRepoWriteRefusal.CLOSES_WITH_OPEN_CRITERION,
    )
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
    "named",
    [_HOST.upper(), f"{_HOST}_lane", f"`{_HOST}`", f"{_HOSTNAME}.local"],
)
async def test_a_host_name_is_refused_in_any_form(named: str, ticket: _Tracker) -> None:
    await _refused(
        _Recorded(*_before_create(), _visibility(private=False)),
        f"Refs OMN-1\n\nrun on {named}",
        EnumRepoWriteRefusal.PUBLIC_HOST_NAME,
    )


@pytest.mark.parametrize("named", LAB_HOSTS)
async def test_a_fixed_list_name_the_host_table_lacks_is_refused(
    named: str, ticket: _Tracker
) -> None:
    result = await _refused(
        _Recorded(*_before_create(), _visibility(private=False)),
        f"Refs OMN-1\n\nrun on {named}",
        EnumRepoWriteRefusal.PUBLIC_HOST_NAME,
    )
    assert named in result.detail


async def test_an_unreadable_host_table_refuses_a_host_shaped_name(
    host_table: Path, ticket: _Tracker
) -> None:
    host_table.unlink()
    await _refused(
        _Recorded(*_before_create(), _visibility(private=False)),
        f"Refs OMN-1\n\nrun on {_UNDECLARED_SHAPE.upper()}",
        EnumRepoWriteRefusal.PUBLIC_HOST_NAME,
    )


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
    result = await _open(transport, body)
    assert isinstance(result, ModelRepoWriteCompleted)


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
    transport = _Recorded(_open_pr())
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
    result = await _edit(transport, body=body)
    assert isinstance(result, ModelRepoWriteCompleted)


@pytest.mark.parametrize(
    ("body", "closed"),
    [
        ("Closes OMN-1", ("OMN-1",)),
        ("fixes: omn-2", ("OMN-2",)),
        ("Closing OMN-1", ("OMN-1",)),
        ("Completes OMN-1", ("OMN-1",)),
        ("Fixing OMN-1", ("OMN-1",)),
        ("Resolving OMN-1", ("OMN-1",)),
        ("Implements OMN-1", ("OMN-1",)),
        ("**Closes** OMN-1", ("OMN-1",)),
        ("__Closes__ **OMN-1**", ("OMN-1",)),
        ("Closes [OMN-1](https://linear.app/x/issue/OMN-1/a-slug)", ("OMN-1",)),
        ("Closes [the ticket](https://linear.app/x/issue/OMN-1/slug)", ("OMN-1",)),
        ("Closes https://linear.app/x/issue/OMN-1/a-slug", ("OMN-1",)),
        ("Closes ticket OMN-1", ("OMN-1",)),
        ("Closes OMN-2, OMN-1", ("OMN-2", "OMN-1")),
        ("Closes OMN-2 and OMN-1", ("OMN-2", "OMN-1")),
        ("Closes:\n- OMN-1\n- OMN-2", ("OMN-1", "OMN-2")),
        ("`Closes OMN-1`", ("OMN-1",)),
        ("```\nCloses OMN-4\n```", ("OMN-4",)),
        ("**Resolves** nothing; Refs OMN-3", ()),
        ("fix(OMN-5): a title form", ()),
        ("prefixes OMN-5 and the closest OMN-6", ()),
        ("Closes [](" * 40, ()),
    ],
)
def test_which_tickets_a_body_closes(body: str, closed: tuple[str, ...]) -> None:
    assert write.closing_tickets(body) == closed


def test_which_words_name_a_lab_host() -> None:
    names = ("kiln901", "loom902")
    text = "on KILN901, loom902.local and kiln901 again"
    assert write.lab_hosts_named(names, text) == ("kiln901", "loom902")
    assert write.lab_hosts_named(names, "a lab host, kiln9010, xkiln901") == ()
