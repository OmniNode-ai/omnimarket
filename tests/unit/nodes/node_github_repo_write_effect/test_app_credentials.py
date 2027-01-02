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
        "pr_ready",
        "pr_edit_draft",
        "repo_variable_set",
        "repo_variable_get",
        "runner_list",
        "runner_remove",
        "runner_group_get",
        "runner_group_member_add",
        "runner_group_member_list",
        "org_secret_set",
        "repo_secret_set",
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
            # This repository carries no caller of the hosted evidence gate.
            not_gated = "call-repo-evidence-gate.yml" in request.path
            return ModelGithubHttpResponse(
                status=404 if not_gated else 200 if request.method == "GET" else 201,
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
    # So has the OMN-27100 ready limit; its stderr line would break the JSON read below.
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
    assert [call.method for call in sent] == ["GET", "GET", "POST"]
    assert calls[0]["repositories"] == ["omnibase_spi"]
    for value in (
        _PERSONAL,
        "synthetic-app",
        "synthetic-private-key",
        "ghs_synthetic-minted-token",
    ):
        assert value not in answer.output
        assert value not in caplog.text


# OMN-27927 class fix: nothing is sent as the writer App until a live read-back
# names it. The operations that reached the App before any live mutation was read
# are frozen here; this set only shrinks, by moving an operation to app_proven
# (with its proof) or to personal_operations. A new operation joins neither.
_APP_UNPROVEN_AT_OMN_27927 = frozenset(
    {
        "pr_edit",
        "pr_close",
        "pr_review_post",
        "pr_thread_reply",
        "pr_thread_resolve",
        "check_run_create",
    }
)


def test_every_write_operation_is_personal_or_has_a_recorded_live_proof():
    choice = ModelGithubIdentityChoice.from_contract(module._CONTRACT_PATH)
    covered = (
        set(choice.personal_operations)
        | set(choice.app_proven)
        | _APP_UNPROVEN_AT_OMN_27927
    )
    uncovered = {op.value for op in EnumRepoWriteOperation} - covered
    assert not uncovered, (
        f"{sorted(uncovered)} would be sent as the writer App with no live proof: "
        "list each in github_identity.personal_operations, or in app_proven with "
        "the live reading that shows GitHub accepts the mutation for the App"
    )
    assert not set(choice.app_proven) & set(choice.personal_operations)
    assert not _APP_UNPROVEN_AT_OMN_27927 & set(choice.app_proven)
    assert all(proof.strip() for proof in choice.app_proven.values())


def test_ready_and_the_draft_toggle_are_not_sent_as_the_app():
    choice = ModelGithubIdentityChoice.from_contract(module._CONTRACT_PATH)
    assert not choice.uses_app("pr_ready")
    assert not choice.uses_app("pr_edit_draft")
    assert choice.uses_app("pr_edit")
    for proven in ("pr_create", "pr_comment", "pr_label"):
        assert proven in choice.app_proven


def _pr_request(operation: str, **fields: Any) -> ModelRepoWriteRequest:
    return ModelRepoWriteRequest(
        correlation_id=uuid4(),
        operation=EnumRepoWriteOperation(operation),
        repo=_REPO,
        requested_by_lane="orchestrator-app-auth-test",
        idempotency_key=f"{operation}-identity",
        pr_number=1,
        expected_head_sha="a" * 40,
        **fields,
    )


@pytest.mark.parametrize(
    ("operation", "fields", "expected"),
    [
        ("pr_ready", {}, "pr_ready"),
        ("pr_edit", {"draft": False}, "pr_edit_draft"),
        ("pr_edit", {"draft": True}, "pr_edit_draft"),
        ("pr_edit", {"draft": False, "title": "t"}, "pr_edit_draft"),
        ("pr_edit", {"title": "t"}, "pr_edit"),
        ("pr_edit", {"body": "b", "base": "dev"}, "pr_edit"),
    ],
)
def test_the_draft_toggle_names_its_own_credential_operation(
    operation, fields, expected
):
    assert _pr_request(operation, **fields).credential_operation == expected


@pytest.mark.parametrize(
    ("operation", "fields", "token"),
    [
        ("pr_ready", {}, _PERSONAL),
        ("pr_edit", {"draft": False}, _PERSONAL),
        ("pr_edit", {"title": "t"}, "ghs_test_writer"),
    ],
)
async def test_a_ready_flip_goes_out_on_the_personal_token(
    monkeypatch, operation, fields, token
):
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP})
    _mints(monkeypatch)
    built: list[SecretStr] = []

    def transport(secret: SecretStr):
        built.append(secret)
        raise RuntimeError("stop before any call")

    monkeypatch.setattr(module, "UrllibGithubLandingTransport", transport)
    with pytest.raises(RuntimeError, match="stop before any call"):
        await _enforcing().handle(_pr_request(operation, **fields))
    assert built == [SecretStr(token)]


# OMN-28116: with the runtime stopped, a host comments as the writer App from its
# own process (--bus inmemory --as-writer-app). Comments only, never on a person's
# token.
_APP_ONLY_COMMENT = (
    "pr-comment",
    f"{_REPO}#1",
    "--as-writer-app",
    "--bus",
    "inmemory",
    "--body",
    "lab reading",
    "--lane",
    "app-auth-test",
    "--timeout-s",
    "2",
)


def _comment_transport(monkeypatch: pytest.MonkeyPatch) -> tuple[list, list]:
    from omnimarket.github_landing.model_github_http_exchange import (
        ModelGithubHttpResponse,
    )

    tokens: list[SecretStr] = []
    sent: list[Any] = []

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
                body={"value": []} if request.method == "GET" else {"id": 7},
            )

    def transport(secret: SecretStr) -> Transport:
        tokens.append(secret)
        return Transport()

    monkeypatch.setattr(module, "UrllibGithubLandingTransport", transport)
    return tokens, sent


def _scm(*argv: str):
    from click.testing import CliRunner

    from omnimarket.handlers.scm.scm_cli import scm_group

    return CliRunner().invoke(scm_group, list(argv), catch_exceptions=False)


def test_as_writer_app_comments_from_this_process(monkeypatch):
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP})
    _mints(monkeypatch)
    tokens, sent = _comment_transport(monkeypatch)
    answer = _scm(*_APP_ONLY_COMMENT)
    assert answer.exit_code == 0, answer.output
    assert json.loads(answer.output)["result"]["comment_id"] == 7
    assert tokens == [SecretStr("ghs_test_writer")]
    assert [call.method for call in sent] == ["GET", "POST"]


@pytest.mark.parametrize(
    "present", [(), ("ONEXBOT_OCC_APP_ID",), ("ONEXBOT_OCC_PRIVATE_KEY",)]
)
def test_as_writer_app_never_sends_on_the_personal_token(monkeypatch, present):
    refs = {name: _APP[name] for name in present}
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **refs})
    tokens, sent = _comment_transport(monkeypatch)
    answer = _scm(*_APP_ONLY_COMMENT)
    assert answer.exit_code == 1, answer.output
    result = json.loads(answer.output)["result"]
    assert result["reason"] == "credential_unavailable"
    assert "app-refs-absent" in result["detail"]
    assert tokens == []
    assert sent == []
    assert _PERSONAL not in answer.output


def test_only_a_comment_can_ask_for_the_writer_app_alone():
    answer = _scm(
        "pr-ready", f"{_REPO}#1", "--as-writer-app", "--lane", "app-auth-test"
    )
    assert answer.exit_code == 2
    assert "No such option" in answer.output
    with pytest.raises(ValueError, match="writer_app_only is read only by pr_comment"):
        ModelRepoWriteRequest(
            correlation_id=uuid4(),
            operation=EnumRepoWriteOperation.PR_READY,
            repo=_REPO,
            requested_by_lane="app-auth-test",
            idempotency_key="app-identity",
            pr_number=1,
            expected_head_sha="a" * 40,
            writer_app_only=True,
        )


def test_an_ordinary_write_does_not_send_the_new_field():
    # A node built before the field forbids unknown ones; only a set flag travels.
    assert "writer_app_only" not in _request().model_dump(mode="json")
