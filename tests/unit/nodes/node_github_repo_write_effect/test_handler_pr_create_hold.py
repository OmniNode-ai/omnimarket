# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway's pr_create sends no POST while a HOLD on the repository is in force, or unread (OMN-20548)."""

from collections.abc import Sequence

import pytest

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
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

from .test_handler_github_repo_write import (
    _NOW,
    _REPO,
    _caller_file_request,
    _NoClaims,
    _not_found,
    _ok,
    _pr,
    _Recorded,
    _req,
    create_pull_request_request,
    open_pulls_for_head_request,
)

pytestmark = pytest.mark.unit

_ID = "2026-12-16T04:00:00Z-orchestrator-a"
_HOLD = (
    f"2026-12-16T04:00:00Z | HOLD | lane=orchestrator-a | id={_ID} | "
    "repo=omnibase_spi | open no pull request here"
)


class Reader:
    def __init__(self, rows: Sequence[str] = (), *, fault: str = "") -> None:
        self.rows, self.fault = tuple(rows), fault
        self.asked: list[str] = []

    def repo_rows(
        self, *, reader: str, repo: str, window_hours: int
    ) -> tuple[str, ...]:
        self.asked.append(repo)
        if self.fault:
            raise LedgerReadError(self.fault)
        return self.rows


def _handler(
    monkeypatch: pytest.MonkeyPatch, transport: _Recorded, reader: Reader
) -> HandlerGithubRepoWriteEffect:
    monkeypatch.setattr(
        "omnimarket.handlers.pr_open_hold_check.default_repo_rows_reader",
        lambda: reader,
    )
    return HandlerGithubRepoWriteEffect(
        transport,
        claim_lookup=_NoClaims(),
        runtime_claims_dir="",
        config=ModelRepoWriteConfig(
            github_mode=EnumRepoWriteMode.DRY_RUN,
            github_mode_by_repository={_REPO: EnumRepoWriteMode.ENFORCE},
        ),
        clock=lambda: _NOW,
    )


def _create() -> object:
    return _req(EnumRepoWriteOperation.PR_CREATE, title="t", head="h1", base="dev")


@pytest.mark.parametrize(
    ("reader", "reason", "said"),
    [
        (Reader([_HOLD]), "repo_held", _HOLD),
        (Reader(fault="reader pause-check exited 69"), "holds_unread", "exited 69"),
    ],
)
async def test_pr_create_refuses_before_any_write(
    monkeypatch: pytest.MonkeyPatch, reader: Reader, reason: str, said: str
) -> None:
    transport = _Recorded([(open_pulls_for_head_request(_REPO, "h1"), _ok([]))])
    result = await _handler(monkeypatch, transport, reader).handle(_create())
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal(reason)
    assert said in result.detail
    assert [r.method for r in transport.sent] == ["GET"]
    assert reader.asked == ["omnibase_spi"]


async def test_pr_create_posts_when_no_hold_is_in_force(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create = create_pull_request_request(
        _REPO, title="t", head="h1", base="dev", body="", draft=False
    )
    transport = _Recorded(
        [
            (open_pulls_for_head_request(_REPO, "h1"), _ok([])),
            (_caller_file_request(), _not_found()),
            (create, _ok(_pr(), status=201)),
        ]
    )
    result = await _handler(monkeypatch, transport, Reader()).handle(_create())
    assert isinstance(result, ModelRepoWriteCompleted)
    assert transport.drained()


async def test_an_existing_pull_request_is_answered_with_no_hold_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _Recorded([(open_pulls_for_head_request(_REPO, "h1"), _ok([_pr()]))])
    reader = Reader([_HOLD])
    result = await _handler(monkeypatch, transport, reader).handle(_create())
    assert isinstance(result, ModelRepoWriteCompleted)
    assert result.replayed is True
    assert reader.asked == []
