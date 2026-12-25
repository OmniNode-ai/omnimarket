# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which GitHub identity each call of the superseded-run sweep is sent as (OMN-28211).

The run lists and the queue reads go out on the reader App, the cancels on the
login, and a reader token that cannot be had cancels nothing.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import SecretStr

from omnimarket.github_app_auth import GitHubAppIdentityError
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.handlers import github_app_installation_token as app_token
from omnimarket.handlers.github_app_installation_token import (
    TOKEN_CACHE,
    MintedToken,
    ModelGithubIdentityChoice,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.handlers import (
    handler_superseded_run_cancel as sweep,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.models import (
    ModelSupersededRunSweepRequest,
)
from tests.golden_chains.superseded_run_cancel.test_golden_chain_superseded_run_cancel import (
    _CONTRACT,
    _GROUP_OLD,
    _NEW,
    _OLD,
    _GithubFake,
    _group_run,
    _queue_body,
    _run,
)

pytestmark = pytest.mark.unit

_REQUEST = ModelSupersededRunSweepRequest(
    correlation_id=UUID("00000000-0000-4000-a000-0000000028b1"),
    repo="OmniNode-ai/omnimarket",
)
APP = "reader-app-value"
LOGIN = "login-value"


class _Sent:
    """One GitHub fake behind the live transport, recording the credential of every call."""

    def __init__(self) -> None:
        self.github = _GithubFake(
            in_progress=[
                _run(1, sha=_OLD, created="2026-10-14T20:00:00Z"),
                _run(2, sha=_NEW, created="2026-10-14T21:00:00Z"),
                _group_run(3, _GROUP_OLD),
            ],
            queues={"main": _queue_body([])},
        )
        self.calls: list[tuple[str, str]] = []

    def transport(self, token: SecretStr) -> _Sent._Transport:
        return self._Transport(self, token.get_secret_value())

    class _Transport:
        def __init__(self, outer: _Sent, value: str) -> None:
            self._outer = outer
            self._value = value

        async def send(
            self, request: ModelGithubHttpRequest
        ) -> ModelGithubHttpResponse:
            cancels = request.path.endswith("/cancel")
            self._outer.calls.append(("cancel" if cancels else "read", self._value))
            return await self._outer.github.send(request)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Sent]:
    recorder = _Sent()
    monkeypatch.setenv("GITHUB_TOKEN", LOGIN)
    for name in ("APP_ID", "APP_PRIVATE_KEY", "INSTALLATION_ID"):
        monkeypatch.delenv(f"ONEX_PR_READER_{name}", raising=False)
    monkeypatch.setattr(sweep, "UrllibGithubLandingTransport", recorder.transport)
    TOKEN_CACHE.clear()
    yield recorder
    TOKEN_CACHE.clear()


def _seed_reader(contract: Path = _CONTRACT) -> None:
    app = ModelGithubIdentityChoice.from_contract(contract).app
    TOKEN_CACHE.get(
        (app.app_id_secret, app.installation_id_secret, "omninode-ai", "*"),
        lambda: MintedToken(SecretStr(APP), time.time() + 3600),
        600,
    )


async def test_reads_go_out_on_the_reader_app_and_cancels_on_the_login(
    sent: _Sent,
) -> None:
    _seed_reader()

    result = await sweep.HandlerSupersededRunCancel().handle(_REQUEST)

    assert {value for kind, value in sent.calls if kind == "read"} == {APP}
    assert {value for kind, value in sent.calls if kind == "cancel"} == {LOGIN}
    assert sorted(sent.github.cancels) == [1, 3]
    assert result.reader_identity == "app: onexbot-pr-reader"


async def test_with_no_reader_app_the_reads_use_the_login_and_the_result_says_so(
    sent: _Sent,
) -> None:
    result = await sweep.HandlerSupersededRunCancel().handle(_REQUEST)

    assert {value for _, value in sent.calls} == {LOGIN}
    assert result.reader_identity == "personal: app-refs-absent"


async def test_a_refused_reader_mint_sends_no_call_and_cancels_nothing(
    sent: _Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> MintedToken:
        raise GitHubAppIdentityError("the mint was refused (HTTP 401)")

    monkeypatch.setenv("ONEX_PR_READER_APP_ID", "1")
    monkeypatch.setenv("ONEX_PR_READER_APP_PRIVATE_KEY", "not-a-key")
    monkeypatch.setattr(app_token, "_mint_with", refuse)

    with pytest.raises(GitHubAppIdentityError):
        await sweep.HandlerSupersededRunCancel().handle(_REQUEST)

    assert sent.calls == []
    assert sent.github.cancels == []


async def test_a_reader_token_github_refuses_cancels_nothing(sent: _Sent) -> None:
    _seed_reader()
    sent.github.list_status = 401

    result = await sweep.HandlerSupersededRunCancel().handle(_REQUEST)

    assert result.read_error
    assert sent.github.cancels == []
    assert {value for _, value in sent.calls} == {APP}
