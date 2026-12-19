# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27927: a gateway read is sent as the reader App, not a person's token.

GitHub gives a person's token 5,000 calls an hour and an installation token of
an App the Enterprise Cloud organization owns 15,000. Every ``onex scm`` read
went out on the operator's token. These tests drive the handler with a store
that holds both credentials and read which token the read transport was built
with: the reader App's minted token for every read the App may make, the
personal token only for a read that needs a permission the App lacks.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.handlers import github_app_installation_token as identity_module
from omnimarket.handlers.github_app_installation_token import (
    TOKEN_CACHE,
    ModelGithubIdentityChoice,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
)
from omnimarket.nodes.node_github_git_credential_effect.protocols.github_app_grant import (
    InstallationTokenGrant,
)
from omnimarket.nodes.node_github_repo_gateway_effect import token_resolver
from omnimarket.nodes.node_github_repo_gateway_effect.handlers import (
    handler_github_repo_gateway as gateway,
)

pytestmark = pytest.mark.unit
REPO = "OmniNode-ai/omnimarket"
_PERSONAL = "personal-token-value"
_STORE = {
    "GITHUB_TOKEN": _PERSONAL,
    "ONEX_PR_READER_APP_ID": "4242",
    "ONEX_PR_READER_APP_PRIVATE_KEY": "reader-private-key",
    "ONEX_PR_READER_INSTALLATION_ID": "164973561",
}


class _Detail:
    """A read transport that answers one PR detail read and records its token."""

    def __init__(self, token: str) -> None:
        self.token = token

    def fetch_pr_detail(self, repo: str, pr_number: int) -> dict[str, Any]:
        return {
            "number": pr_number,
            "title": "t",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": None,
            "headRefName": "h",
            "baseRefName": "dev",
            "merged": False,
            "mergeCommitOid": None,
            "reviewThreads": [],
            "statusCheckRollup": [],
            "rollupState": "SUCCESS",
        }

    def fetch_branch_protection(self, repo: str) -> int | None:
        return 0


@pytest.fixture
def wired(monkeypatch, tmp_path) -> dict[str, list[Any]]:
    overlay = tmp_path / "github_job_logs"
    overlay.mkdir()
    (overlay / "overlay.yaml").write_text(f"root: {tmp_path / 'bytes'}\n")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    TOKEN_CACHE.clear()
    seen: dict[str, list[Any]] = {"mints": [], "transports": []}

    async def lookup(ref: str, *, env_var_fallback: str, required: bool = True):
        value = _STORE.get(ref)
        return None if value is None else SecretStr(value)

    def mint(**kwargs: Any) -> InstallationTokenGrant:
        seen["mints"].append(kwargs)
        return InstallationTokenGrant(
            token="ghs_test_reader",
            expires_at="2099-01-01T00:00:00Z",
            permissions=dict(kwargs["permissions"]),
            repositories=None,
        )

    def transport(token: str) -> _Detail:
        built = _Detail(token)
        seen["transports"].append(built)
        return built

    monkeypatch.setattr(identity_module, "resolve_api_key_async", lookup)
    monkeypatch.setattr(identity_module, "mint_installation_token_grant", mint)
    monkeypatch.setattr(gateway, "RealGitHubReadTransport", transport)
    yield seen
    TOKEN_CACHE.clear()


def _read(operation: EnumGithubGatewayOperation, **fields: Any) -> None:
    request = ModelGithubGatewayRequest(operation=operation, repo=REPO, **fields)
    asyncio.run(gateway.HandlerGithubRepoGatewayEffect().handle(request))


def test_a_pr_read_is_sent_with_the_reader_app_token(wired) -> None:
    _read(EnumGithubGatewayOperation.PR_STATUS, pr_number=7)
    assert [t.token for t in wired["transports"]] == ["ghs_test_reader"]
    assert len(wired["mints"]) == 1
    mint = wired["mints"][0]
    assert mint["installation_id"] == 164973561
    assert mint["repositories"] is None
    assert mint["permissions"] == {
        "metadata": "read",
        "contents": "read",
        "pull_requests": "read",
        "checks": "read",
        "statuses": "read",
        "actions": "read",
    }


def test_repeated_reads_reuse_one_minted_token(wired) -> None:
    _read(EnumGithubGatewayOperation.PR_STATUS, pr_number=7)
    _read(EnumGithubGatewayOperation.REVIEW_GATE, pr_number=7)
    assert [t.token for t in wired["transports"]] == ["ghs_test_reader"] * 2
    assert len(wired["mints"]) == 1


def test_branch_protection_needs_administration_and_stays_personal(wired) -> None:
    _read(EnumGithubGatewayOperation.BRANCH_PROTECTION)
    assert [t.token for t in wired["transports"]] == [_PERSONAL]
    assert wired["mints"] == []


def test_contract_names_the_reader_app_and_only_real_operations() -> None:
    choice = ModelGithubIdentityChoice.from_contract(token_resolver._CONTRACT_PATH)
    assert choice.app.name == "onexbot-pr-reader"
    assert set(choice.app.permissions.values()) == {"read"}
    operations = {op.value for op in EnumGithubGatewayOperation}
    assert set(choice.personal_operations) <= operations
    contract = yaml.safe_load(token_resolver._CONTRACT_PATH.read_text())
    for ref in (
        choice.personal_secret,
        choice.app.app_id_secret,
        choice.app.private_key_secret,
        choice.app.installation_id_secret,
    ):
        assert ref in contract["secrets"]
