# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which identity a write is sent as, at the live boundary (OMN-27927).

A pull request write the writer App (onexbot-occ-writer) may make is sent with
its installation token, minted for the one repository and cached; a write that
needs a permission the App lacks keeps the personal token; the App's refs absent
selects the personal token; a refused mint is a credential_unavailable failure
and never switches identity. No secret value reaches a log or a failure.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import uuid4

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.github_api import GitHubApiError
from omnimarket.handlers import github_app_installation_token as identity_module
from omnimarket.handlers.github_app_installation_token import (
    TOKEN_CACHE,
    EnumGithubIdentity,
    ModelGithubIdentityChoice,
)
from omnimarket.nodes.node_github_git_credential_effect.protocols.github_app_grant import (
    InstallationTokenGrant,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers import (
    handler_github_repo_write as module,
)
from omnimarket.nodes.node_github_repo_write_effect.models import (
    EnumRepoWriteOperation,
    ModelRepoWriteFailed,
    ModelRepoWriteRequest,
)

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omnimarket"
_PERSONAL = "personal-token-value"
_APP = {
    "ONEXBOT_OCC_APP_ID": "test-app-id",
    "ONEXBOT_OCC_PRIVATE_KEY": "test-private-key",
    "ONEXBOT_OCC_INSTALLATION_ID": "148180820",
}


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ONEX_AUTOMATION_ACTOR_ID", raising=False)
    TOKEN_CACHE.clear()
    yield
    TOKEN_CACHE.clear()


def _store(monkeypatch: pytest.MonkeyPatch, values: dict[str, str]) -> list[str]:
    seen: list[str] = []

    async def resolve(ref: str, *, env_var_fallback: str, required: bool = True):
        assert env_var_fallback == ref
        assert required is False
        seen.append(ref)
        value = values.get(ref)
        return None if value is None else SecretStr(value)

    monkeypatch.setattr(identity_module, "resolve_api_key_async", resolve)
    return seen


def _mints(monkeypatch: pytest.MonkeyPatch, token: str = "ghs_test_writer") -> list:
    calls: list[dict[str, Any]] = []

    def mint(**kwargs: Any) -> InstallationTokenGrant:
        calls.append(kwargs)
        return InstallationTokenGrant(
            token=token,
            expires_at="2099-01-01T00:00:00Z",
            permissions=dict(kwargs["permissions"]),
            repositories=tuple(kwargs["repositories"] or ()),
        )

    monkeypatch.setattr(identity_module, "mint_installation_token_grant", mint)
    return calls


@pytest.mark.parametrize(
    "operation",
    [
        "pr_create",
        "pr_edit",
        "pr_close",
        "pr_comment",
        "pr_label",
        "pr_review_post",
        "pr_thread_reply",
        "pr_thread_resolve",
        "check_run_create",
    ],
)
async def test_pr_writes_are_sent_as_the_writer_app(monkeypatch, operation):
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP})
    calls = _mints(monkeypatch)
    credential = await module.HandlerGithubRepoWriteEffect()._credential(
        _REPO, operation
    )
    assert credential.identity is EnumGithubIdentity.APP
    assert credential.reason == "onexbot-occ-writer"
    assert credential.token == SecretStr("ghs_test_writer")
    assert calls == [
        {
            "app_id": "test-app-id",
            "private_key_pem": "test-private-key",
            "org": "OmniNode-ai",
            "repositories": ["omnimarket"],
            "permissions": {
                "metadata": "read",
                "contents": "read",
                "pull_requests": "write",
                "checks": "write",
            },
            "private_key_ref": "ONEXBOT_OCC_PRIVATE_KEY",
            "installation_id": 148180820,
        }
    ]


@pytest.mark.parametrize(
    "operation",
    [
        "repo_variable_set",
        "repo_variable_get",
        "runner_list",
        "runner_remove",
        "runner_group_get",
        "org_secret_set",
        "commit_status_create",
        "required_context_apply",
        "workflow_dispatch",
    ],
)
async def test_writes_the_app_cannot_make_keep_the_personal_token(
    monkeypatch, operation
):
    seen = _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP})
    calls = _mints(monkeypatch)
    credential = await module.HandlerGithubRepoWriteEffect()._credential(
        _REPO, operation
    )
    assert credential.identity is EnumGithubIdentity.PERSONAL
    assert credential.token == SecretStr(_PERSONAL)
    assert credential.reason.startswith("needs ")
    assert seen == ["GITHUB_TOKEN"]
    assert calls == []


async def test_the_minted_token_is_reused_for_the_next_write(monkeypatch):
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP})
    calls = _mints(monkeypatch)
    handler = module.HandlerGithubRepoWriteEffect()
    await handler._credential(_REPO, "pr_comment")
    await handler._credential(_REPO, "pr_edit")
    assert len(calls) == 1


async def test_absent_app_refs_use_the_personal_token(monkeypatch):
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL})
    calls = _mints(monkeypatch)
    credential = await module.HandlerGithubRepoWriteEffect()._credential(
        _REPO, "pr_comment"
    )
    assert credential.identity is EnumGithubIdentity.PERSONAL
    assert credential.reason == "app-refs-absent"
    assert calls == []


def _request() -> ModelRepoWriteRequest:
    return ModelRepoWriteRequest(
        correlation_id=uuid4(),
        operation=EnumRepoWriteOperation.PR_COMMENT,
        repo=_REPO,
        requested_by_lane="app-auth-test",
        idempotency_key="app-identity",
        pr_number=1,
        body="hello",
    )


def _enforcing() -> module.HandlerGithubRepoWriteEffect:
    from omnimarket.nodes.node_github_repo_write_effect.models import (
        EnumRepoWriteMode,
        ModelRepoWriteConfig,
    )

    return module.HandlerGithubRepoWriteEffect(
        runtime_claims_dir="",
        config=ModelRepoWriteConfig(github_mode=EnumRepoWriteMode.ENFORCE),
    )


async def test_a_refused_mint_is_credential_unavailable_and_never_personal(
    monkeypatch, caplog
):
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP})

    def refuse(**_kwargs: Any) -> InstallationTokenGrant:
        raise GitHubApiError("test-private-key leaked body", status_code=401)

    monkeypatch.setattr(identity_module, "mint_installation_token_grant", refuse)
    built: list[SecretStr] = []
    monkeypatch.setattr(module, "UrllibGithubLandingTransport", built.append)
    caplog.set_level(logging.DEBUG)
    result = await _enforcing().handle(_request())
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason.value == "credential_unavailable"
    assert "HTTP 401" in result.detail
    assert built == []
    for value in (_PERSONAL, "test-private-key", "test-app-id"):
        assert value not in result.detail
        assert value not in caplog.text


async def test_no_credential_at_all_is_a_failure_terminal(monkeypatch):
    _store(monkeypatch, {})
    result = await _enforcing().handle(_request())
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason.value == "credential_unavailable"
    assert "GITHUB_TOKEN" in result.detail
    assert result.requests == ()


async def test_store_errors_name_the_ref_and_never_the_value(monkeypatch, caplog):
    from omnimarket.inference.secret_store_resolver import (
        SecretStoreConfigurationError,
    )

    async def broken(*_args: Any, **_kwargs: Any):
        raise SecretStoreConfigurationError(
            "Missing or blank: ['INFISICAL_ENVIRONMENT_SLUG']."
        )

    monkeypatch.setattr(identity_module, "resolve_api_key_async", broken)
    with pytest.raises(module.GitHubAppCredentialMissingError) as caught:
        await module.HandlerGithubRepoWriteEffect()._credential(_REPO, "pr_comment")
    assert "ONEXBOT_OCC_APP_ID" in str(caught.value)
    assert "INFISICAL_ENVIRONMENT_SLUG" in str(caught.value)
    assert caught.value.__suppress_context__

    async def leaky(*_args: Any, **_kwargs: Any):
        raise RuntimeError("sensitive-store-exception")

    monkeypatch.setattr(identity_module, "resolve_api_key_async", leaky)
    with pytest.raises(module.GitHubAppCredentialMissingError) as caught:
        await module.HandlerGithubRepoWriteEffect()._credential(_REPO, "pr_comment")
    assert "sensitive-store-exception" not in str(caught.value)
    assert "sensitive-store-exception" not in caplog.text


def test_contract_names_the_writer_app_and_only_real_operations():
    choice = ModelGithubIdentityChoice.from_contract(module._CONTRACT_PATH)
    assert choice.app.name == "onexbot-occ-writer"
    assert choice.app.narrow_to_repository is True
    operations = {op.value for op in EnumRepoWriteOperation}
    assert set(choice.personal_operations) <= operations | {"pr_edit_draft"}
    contract = yaml.safe_load(module._CONTRACT_PATH.read_text())
    assert contract["secrets"][choice.personal_secret]["required"] is True
    for ref in (
        choice.app.app_id_secret,
        choice.app.private_key_secret,
        choice.app.installation_id_secret,
    ):
        assert contract["secrets"][ref]["required"] is False


def test_inmemory_cli_pr_create_goes_out_as_the_writer_app(monkeypatch, caplog):
    from click.testing import CliRunner

    from omnimarket.github_landing.model_github_http_exchange import (
        ModelGithubHttpResponse,
    )
    from omnimarket.handlers.scm import scm_cli
    from omnimarket.handlers.scm.scm_cli import scm_group

    _store(
        monkeypatch,
        {
            "GITHUB_TOKEN": _PERSONAL,
            "ONEXBOT_OCC_APP_ID": "synthetic-app",
            "ONEXBOT_OCC_PRIVATE_KEY": "synthetic-private-key",
        },
    )
    calls = _mints(monkeypatch, token="ghs_synthetic-minted-token")
    sent = []

    class Transport:
        async def send(self, request):
            sent.append(request)
            return ModelGithubHttpResponse(
                status=200 if request.method == "GET" else 201,
                headers={
                    "x-ratelimit-limit": "15000",
                    "x-ratelimit-remaining": "14900",
                    "x-ratelimit-used": "100",
                    "x-ratelimit-reset": "9999999999",
                    "x-ratelimit-resource": "core",
                },
                body={"value": []} if request.method == "GET" else {"number": 23},
            )

    def transport(secret):
        assert secret == SecretStr("ghs_synthetic-minted-token")
        return Transport()

    monkeypatch.setattr(module, "UrllibGithubLandingTransport", transport)
    # This test covers app credentials; the OMN-17427 duplicate guard has its own suite.
    monkeypatch.setattr(scm_cli, "refuse_or_continue", lambda **_: None)
    caplog.set_level(logging.DEBUG)
    answer = CliRunner().invoke(
        scm_group,
        [
            "pr-create",
            "OmniNode-ai/omnibase_spi",
            "--head",
            "probe",
            "--base",
            "dev",
            "--title",
            "test",
            "--body",
            "test",
            "--lane",
            "app-auth-test",
            "--bus",
            "inmemory",
            "--timeout-s",
            "2",
        ],
        catch_exceptions=False,
    )
    assert answer.exit_code == 0, answer.output
    payload = json.loads(answer.output)
    assert payload["result"]["pr_number"] == 23
    assert payload["bus"]["terminal_topic"].endswith("github-repo-write-completed.v1")
    assert [call.method for call in sent] == ["GET", "POST"]
    assert calls[0]["repositories"] == ["omnibase_spi"]
    for value in (
        _PERSONAL,
        "synthetic-app",
        "synthetic-private-key",
        "ghs_synthetic-minted-token",
    ):
        assert value not in answer.output
        assert value not in caplog.text


#: Operations sent as the writer App, each with its proof. An operation moves to
#: the App only by a live reading of one such write made under it (OMN-27927
#: AC2); until then it stays under github_identity.personal_operations.
_APP_PROVEN = {
    "pr_create": "live: opened as onexbot-occ-writer",
    "pr_comment": "live: comment as onexbot-occ-writer",
    "pr_label": "live: label write as onexbot-occ-writer",
    "pr_edit": "carried: title/body/base edit; the draft toggle is pr_edit_draft",
    "pr_close": "carried: not yet read live",
    "pr_review_post": "carried: not yet read live",
    "pr_thread_reply": "carried: not yet read live",
    "pr_thread_resolve": "carried: not yet read live",
    "check_run_create": "carried: not yet read live",
}


@pytest.mark.parametrize("operation", ["pr_ready", "pr_edit_draft"])
async def test_ready_and_draft_toggle_send_the_personal_token(monkeypatch, operation):
    seen = _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP})
    calls = _mints(monkeypatch)
    credential = await module.HandlerGithubRepoWriteEffect()._credential(
        _REPO, operation
    )
    assert credential.identity is EnumGithubIdentity.PERSONAL
    assert credential.token == SecretStr(_PERSONAL)
    assert credential.reason.startswith("needs ")
    assert seen == ["GITHUB_TOKEN"]
    assert calls == []


@pytest.mark.parametrize(
    ("operation", "draft", "expected"),
    [
        (EnumRepoWriteOperation.PR_READY, None, "pr_ready"),
        (EnumRepoWriteOperation.PR_EDIT, False, "pr_edit_draft"),
        (EnumRepoWriteOperation.PR_EDIT, True, "pr_edit_draft"),
        (EnumRepoWriteOperation.PR_EDIT, None, "pr_edit"),
        (EnumRepoWriteOperation.PR_COMMENT, None, "pr_comment"),
    ],
)
async def test_the_handler_names_the_draft_toggle_as_its_own_credential_key(
    monkeypatch, operation, draft, expected
):
    handler = _enforcing()
    keys: list[str] = []

    async def record(repo: str, key: str):
        keys.append(key)
        raise module.GitHubAppCredentialMissingError("stop after the choice")

    monkeypatch.setattr(handler, "_credential", record)
    request = ModelRepoWriteRequest(
        correlation_id=uuid4(),
        operation=operation,
        repo=_REPO,
        requested_by_lane="app-auth-test",
        idempotency_key="draft-key",
        pr_number=1,
        expected_head_sha="a" * 40,
        body="x" if operation is not EnumRepoWriteOperation.PR_READY else None,
        draft=draft,
    )
    result = await handler.handle(request)
    assert isinstance(result, ModelRepoWriteFailed)
    assert keys == [expected]


def test_every_operation_is_personal_or_in_the_app_proven_record():
    choice = ModelGithubIdentityChoice.from_contract(module._CONTRACT_PATH)
    personal = set(choice.personal_operations)
    proven = set(_APP_PROVEN)
    assert personal.isdisjoint(proven)
    operations = {op.value for op in EnumRepoWriteOperation}
    assert operations - personal - proven == set()
    assert {"pr_create", "pr_comment", "pr_label"} <= proven
    assert {"pr_ready", "pr_edit_draft"} <= personal
