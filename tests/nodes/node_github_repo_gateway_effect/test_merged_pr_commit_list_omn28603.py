# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28603: a merged pull request's original commits, with proof none is missing."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import pytest

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.models.github_landing.model_transport_error import (
    GitHubRateLimitedError,
    GitHubTransportError,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch

from .recorded_transport import (
    REPO,
    JsonExchange,
    RecordedGatewayTransport,
    get,
    json_response,
)

MERGE_SHA = "f" * 40
NUMBER = 4211
PR_PATH = f"/repos/{REPO}/pulls/{NUMBER}"
FIRST_PAGE = f"{PR_PATH}/commits?per_page=100"


def _sha(index: int) -> str:
    return hashlib.sha1(str(index).encode(), usedforsecurity=False).hexdigest()


def _message(index: int) -> str:
    return f"commit {index}\n\nbody\n\nCo-Authored-By: worker-{index}"


def _commit(index: int) -> dict[str, object]:
    return {"sha": _sha(index), "commit": {"message": _message(index)}}


def _pull(
    count: object,
    *,
    head: str,
    merged: bool = True,
    merge_sha: str = MERGE_SHA,
    repo: str = REPO,
    number: int = NUMBER,
) -> dict[str, object]:
    body: dict[str, object] = {
        "number": number,
        "state": "closed" if merged else "open",
        "merged": merged,
        "merge_commit_sha": merge_sha,
        "merged_at": "2026-12-27T10:00:00Z" if merged else None,
        "head": {"ref": "topic", "sha": head},
        "base": {"ref": "dev", "repo": {"full_name": repo}},
    }
    if count is not None:
        body["commits"] = count
    return body


def _page(number: int) -> str:
    return f"{PR_PATH}/commits?per_page=100&page={number}"


def _exchanges(
    before: dict[str, object],
    pages: list[list[dict[str, object]]],
    after: dict[str, object] | None = None,
) -> list[JsonExchange]:
    """PR read, the commit pages linked by ``rel=next``, then the PR read again."""
    exchanges = [JsonExchange(get(PR_PATH), json_response(before))]
    for index, items in enumerate(pages):
        path = FIRST_PAGE if index == 0 else _page(index + 1)
        more = index + 1 < len(pages)
        exchanges.append(
            JsonExchange(
                get(path),
                json_response(
                    list(items), next_path=_page(index + 2) if more else None
                ),
            )
        )
    exchanges.append(JsonExchange(get(PR_PATH), json_response(after or before)))
    return exchanges


def _read(
    exchanges: list[JsonExchange], *, include_commits: bool = True
) -> tuple[ModelMergedPrResult, RecordedGatewayTransport]:
    transport = RecordedGatewayTransport(exchanges=list(exchanges))
    request = ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.MERGED_PR,
        repo=REPO,
        pr_number=NUMBER,
    )
    if include_commits:
        request = request.model_copy(update={"include_commits": True})
    return _routed(transport, request), transport


def _routed(
    transport: RecordedGatewayTransport, request: ModelGithubGatewayRequest
) -> ModelMergedPrResult:
    """The read as the gateway routes it."""
    result = dispatch(request, transport)
    assert isinstance(result, ModelMergedPrResult)
    return result


def _three_pages() -> list[list[dict[str, object]]]:
    items = [_commit(i) for i in range(205)]
    return [items[:100], items[100:200], items[200:]]


@pytest.mark.parametrize("count", [1, 3, 205, 249])
def test_commit_list_is_proven_whole(count: int) -> None:
    items = [_commit(i) for i in range(count)]
    pages = [items[i : i + 100] for i in range(0, count, 100)]
    before = _pull(count, head=_sha(count - 1))

    result, transport = _read(_exchanges(before, pages))

    transport.assert_drained()
    listed = result.commit_list
    assert listed is not None
    assert listed.complete is True
    assert listed.unknown_reason is None
    assert (listed.expected_count, listed.read_count) == (count, count)
    assert [c.sha for c in listed.commits] == [_sha(i) for i in range(count)]
    assert [c.message for c in listed.commits] == [_message(i) for i in range(count)]


def _unknown_cases() -> dict[str, tuple[str, list[JsonExchange]]]:
    pages = _three_pages()
    head = _sha(204)
    whole = _pull(205, head=head)
    three = [_commit(i) for i in range(3)]
    small = _pull(3, head=_sha(2))
    no_message = [three[0], {"sha": _sha(1), "commit": {}}, three[2]]
    capped = _pull(250, head=_sha(249))
    return {
        "lost_middle_page": (
            "count_mismatch",
            _exchanges(whole, [pages[0], [], pages[2]]),
        ),
        "page_refused": (
            "page_unread",
            [
                JsonExchange(get(PR_PATH), json_response(small)),
                JsonExchange(get(FIRST_PAGE), json_response({}, status=502)),
            ],
        ),
        "page_twice": (
            "duplicate_commit",
            _exchanges(whole, [pages[0], pages[0], pages[2]]),
        ),
        "head_moved": (
            "changed_while_reading",
            _exchanges(small, [three], after=_pull(3, head=_sha(9))),
        ),
        "merge_id_changed": (
            "changed_while_reading",
            _exchanges(
                small, [three], after=_pull(3, head=_sha(2), merge_sha="e" * 40)
            ),
        ),
        "repository_changed": (
            "changed_while_reading",
            _exchanges(small, [three], after=_pull(3, head=_sha(2), repo="o/other")),
        ),
        "number_changed": (
            "changed_while_reading",
            _exchanges(small, [three], after=_pull(3, head=_sha(2), number=1)),
        ),
        "merged_state_changed": (
            "changed_while_reading",
            _exchanges(small, [three], after=_pull(3, head=_sha(2), merged=False)),
        ),
        "missing_number": (
            "missing_count",
            [JsonExchange(get(PR_PATH), json_response(_pull(None, head=_sha(2))))],
        ),
        "missing_message": ("missing_message", _exchanges(small, [no_message])),
        "missing_id": (
            "missing_commit_id",
            _exchanges(small, [[three[0], {"commit": {"message": "m"}}, three[2]]]),
        ),
        "head_not_last": (
            "head_not_last",
            _exchanges(small, [[three[2], three[0], three[1]]]),
        ),
        "list_at_cap": (
            "list_at_cap",
            [JsonExchange(get(PR_PATH), json_response(capped))],
        ),
        "not_merged": (
            "not_merged",
            [
                JsonExchange(
                    get(PR_PATH), json_response(_pull(3, head=_sha(2), merged=False))
                )
            ],
        ),
        "too_large": (
            "messages_too_large",
            _exchanges(
                _pull(1, head=_sha(0)),
                [[{"sha": _sha(0), "commit": {"message": "x" * 600_000}}]],
            ),
        ),
    }


@pytest.mark.parametrize("case", sorted(_unknown_cases()))
def test_incomplete_commit_list_is_unknown(case: str) -> None:
    reason, exchanges = _unknown_cases()[case]

    result, transport = _read(exchanges)

    transport.assert_drained()
    listed = result.commit_list
    assert listed is not None
    assert listed.complete is False
    assert listed.unknown_reason == reason
    assert listed.commits == []
    assert "Co-Authored-By" not in result.model_dump_json()


@dataclass
class _PageRaisesTransport(RecordedGatewayTransport):
    """Replays the recorded exchanges; one path gets no response and raises."""

    failing_path: str = ""
    failure: Exception | None = None

    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        if request.path == self.failing_path and self.failure is not None:
            self.sent.append(request)
            raise self.failure
        return super().send_sync(request)


def _read_with_a_failing_second_page(
    failure: Exception,
) -> tuple[ModelMergedPrResult, _PageRaisesTransport]:
    pages = _three_pages()
    transport = _PageRaisesTransport(
        exchanges=_exchanges(_pull(205, head=_sha(204)), pages)[:2],
        failing_path=_page(2),
        failure=failure,
    )
    request = ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.MERGED_PR,
        repo=REPO,
        pr_number=NUMBER,
        include_commits=True,
    )
    return _routed(transport, request), transport


def test_incomplete_commit_list_is_unknown_when_a_page_gets_no_response() -> None:
    result, transport = _read_with_a_failing_second_page(
        GitHubTransportError("GitHub request failed: timed out")
    )

    transport.assert_drained()
    listed = result.commit_list
    assert listed is not None
    assert listed.complete is False
    assert listed.unknown_reason == "page_unread"
    assert (listed.expected_count, listed.read_count) == (205, 100)
    assert listed.commits == []
    assert "Co-Authored-By" not in result.model_dump_json()


def test_a_rate_limit_on_a_commit_page_is_still_raised() -> None:
    """The handler turns this into its typed rate_limited answer, not a list."""
    refusal = GitHubRateLimitedError("quota", http_status=429)

    with pytest.raises(GitHubRateLimitedError):
        _read_with_a_failing_second_page(refusal)


def test_plain_merged_read_is_unchanged() -> None:
    """Against the same PR, only the caller that asks costs more than one request."""
    before = _pull(3, head=_sha(2))
    items = [_commit(i) for i in range(3)]
    plain_answer = {
        "operation": "merged_pr",
        "repo": REPO,
        "pr_number": NUMBER,
        "state": "MERGED",
        "merged": True,
        "head_sha": _sha(2),
        "head_ref": "topic",
        "base_ref": "dev",
        "merge_commit_sha": MERGE_SHA,
        "merged_at": "2026-12-27T10:00:00Z",
    }

    plain, plain_transport = _read(
        [JsonExchange(get(PR_PATH), json_response(before))], include_commits=False
    )
    asked, asked_transport = _read(_exchanges(before, [items]))

    plain_transport.assert_drained()
    asked_transport.assert_drained()
    assert len(plain_transport.sent) == 1
    assert len(asked_transport.sent) == 3
    assert plain.model_dump(mode="json") == plain_answer
    asked_answer = asked.model_dump(mode="json")
    commit_list = asked_answer.pop("commit_list")
    assert commit_list["complete"] is True
    assert asked_answer == plain_answer


def test_plain_merged_read_is_unchanged_on_the_wire() -> None:
    request = ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.MERGED_PR, repo=REPO, pr_number=NUMBER
    )

    assert "include_commits" not in request.model_dump(mode="json")


def test_include_commits_is_refused_off_merged_pr() -> None:
    with pytest.raises(ValueError, match="include_commits"):
        ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.PR_TEXT,
            repo=REPO,
            pr_number=NUMBER,
            include_commits=True,
        )


def test_the_declared_handler_answers_as_the_dispatched_read() -> None:
    """The class contract.yaml names reads the same pull request the same way."""
    # Imported here, so the other tests still run against a tree without it.
    from omnimarket.nodes.node_github_repo_gateway_effect.handlers.handler_merged_pr_read import (
        HandlerMergedPrRead,
    )

    items = [_commit(i) for i in range(3)]
    exchanges = _exchanges(_pull(3, head=_sha(2)), [items])
    dispatched, _transport = _read(exchanges)
    transport = RecordedGatewayTransport(exchanges=list(exchanges))
    request = ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.MERGED_PR,
        repo=REPO,
        pr_number=NUMBER,
        include_commits=True,
    )

    answered = HandlerMergedPrRead().handle(request, transport)

    transport.assert_drained()
    assert answered == dispatched
