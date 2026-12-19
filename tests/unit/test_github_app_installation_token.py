# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The identity a GitHub call is sent as, and the cached App token (OMN-27927).

Pins:

* an operation the App can do is sent with the App's installation token, minted
  with exactly the declared permissions (and one repository when narrowed);
* an operation under ``personal_operations`` is sent with the personal token
  and never mints;
* the App's id or key absent from the store selects the personal token and says
  so; a refused mint or a grant wider than asked raises and never switches;
* a cached token is reused until less than the margin of its life remains,
  then minted again;
* quota readings are kept per identity, so one bucket's reading never refuses a
  call on another.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.events.pr_landing_github.model_github_quota_reading import (
    ModelGithubQuotaReading,
)
from omnimarket.github_api import GitHubApiError
from omnimarket.github_app_auth import (
    GitHubAppCredentialMissingError,
    GitHubAppIdentityError,
)
from omnimarket.handlers import github_app_installation_token as module
from omnimarket.handlers.github_app_installation_token import (
    EnumGithubIdentity,
    InstallationTokenCache,
    MintedToken,
    github_credential,
    github_credential_async,
)
from omnimarket.handlers.github_quota_readings import GithubQuotaReadings
from omnimarket.nodes.node_github_git_credential_effect.protocols.github_app_grant import (
    InstallationTokenGrant,
)

pytestmark = pytest.mark.unit

_PERSONAL = "personal-token-value"
_EXPIRES = "2030-01-01T01:00:00Z"
_EXPIRES_EPOCH = 1893459600.0


def _contract(tmp_path: Path, *, narrow: bool = True) -> Path:
    path = tmp_path / "contract.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "node_example_effect",
                "github_identity": {
                    "personal_secret": "GITHUB_TOKEN",
                    "refresh_margin_seconds": 600,
                    "app": {
                        "name": "example-writer",
                        "app_id_secret": "EXAMPLE_APP_ID",
                        "private_key_secret": "EXAMPLE_APP_KEY",
                        "installation_id_secret": "EXAMPLE_INSTALLATION_ID",
                        "narrow_to_repository": narrow,
                        "permissions": {
                            "metadata": "read",
                            "pull_requests": "write",
                        },
                    },
                    "personal_operations": {
                        "repo_variable_set": "Variables: Read and write (repository)"
                    },
                },
                "secrets": {
                    "GITHUB_TOKEN": {"required": True},
                    "EXAMPLE_APP_ID": {"required": False},
                    "EXAMPLE_APP_KEY": {"required": False},
                    "EXAMPLE_INSTALLATION_ID": {"required": False},
                },
            }
        )
    )
    return path


_APP_REFS = {
    "EXAMPLE_APP_ID": "12345",
    "EXAMPLE_APP_KEY": "example-private-key",
    "EXAMPLE_INSTALLATION_ID": "777",
}


def _store(monkeypatch: pytest.MonkeyPatch, values: dict[str, str]) -> list[str]:
    seen: list[str] = []

    def lookup(ref: str, *, env_var_fallback: str, required: bool = True):
        assert env_var_fallback == ref
        assert required is False
        seen.append(ref)
        value = values.get(ref)
        return None if value is None else SecretStr(value)

    async def lookup_async(ref: str, *, env_var_fallback: str, required: bool = True):
        return lookup(ref, env_var_fallback=env_var_fallback, required=required)

    monkeypatch.setattr(module, "resolve_api_key", lookup)
    monkeypatch.setattr(module, "resolve_api_key_async", lookup_async)
    return seen


class _Mints:
    def __init__(self, *, permissions: dict[str, str] | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self._permissions = permissions

    def __call__(self, **kwargs: object) -> InstallationTokenGrant:
        self.calls.append(kwargs)
        asked = kwargs["permissions"]
        assert isinstance(asked, dict)
        return InstallationTokenGrant(
            token=f"ghs_test_minted_{len(self.calls)}",
            expires_at=_EXPIRES,
            permissions=dict(self._permissions or asked),
            repositories=None,
        )


def _mints(monkeypatch: pytest.MonkeyPatch, **kwargs: dict[str, str]) -> _Mints:
    mints = _Mints(**kwargs)
    monkeypatch.setattr(module, "mint_installation_token_grant", mints)
    return mints


def _cache(now: list[float]) -> InstallationTokenCache:
    return InstallationTokenCache(clock=lambda: now[0])


# --- the choice -------------------------------------------------------------


async def test_app_operation_sends_the_minted_app_token(monkeypatch, tmp_path):
    contract = _contract(tmp_path)
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP_REFS})
    mints = _mints(monkeypatch)
    credential = await github_credential_async(
        contract, "pr_comment", repo="OmniNode-ai/omnimarket", cache=_cache([0.0])
    )
    assert credential.identity is EnumGithubIdentity.APP
    assert credential.reason == "example-writer"
    assert credential.token.get_secret_value() == "ghs_test_minted_1"
    assert mints.calls == [
        {
            "app_id": "12345",
            "private_key_pem": "example-private-key",
            "org": "OmniNode-ai",
            "repositories": ["omnimarket"],
            "permissions": {"metadata": "read", "pull_requests": "write"},
            "private_key_ref": "EXAMPLE_APP_KEY",
            "installation_id": 777,
        }
    ]


def test_an_unnarrowed_app_mints_for_every_repository(monkeypatch, tmp_path):
    contract = _contract(tmp_path, narrow=False)
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP_REFS})
    mints = _mints(monkeypatch)
    cache = _cache([0.0])
    github_credential(contract, "pr_status", repo="OmniNode-ai/omnimarket", cache=cache)
    github_credential(contract, "pr_status", repo="OmniNode-ai/omniclaude", cache=cache)
    assert len(mints.calls) == 1
    assert mints.calls[0]["repositories"] is None


async def test_personal_operation_never_mints(monkeypatch, tmp_path):
    contract = _contract(tmp_path)
    seen = _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP_REFS})
    mints = _mints(monkeypatch)
    credential = await github_credential_async(
        contract,
        "repo_variable_set",
        repo="OmniNode-ai/omnimarket",
        cache=_cache([0.0]),
    )
    assert credential.identity is EnumGithubIdentity.PERSONAL
    assert credential.token.get_secret_value() == _PERSONAL
    assert credential.reason == "needs Variables: Read and write (repository)"
    assert seen == ["GITHUB_TOKEN"]
    assert mints.calls == []


async def test_absent_app_refs_use_the_personal_token_and_say_so(monkeypatch, tmp_path):
    contract = _contract(tmp_path)
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL})
    mints = _mints(monkeypatch)
    credential = await github_credential_async(
        contract, "pr_comment", repo="OmniNode-ai/omnimarket", cache=_cache([0.0])
    )
    assert credential.identity is EnumGithubIdentity.PERSONAL
    assert credential.reason == "app-refs-absent"
    assert mints.calls == []


async def test_no_credential_at_all_is_refused_naming_the_ref(monkeypatch, tmp_path):
    contract = _contract(tmp_path)
    _store(monkeypatch, {})
    with pytest.raises(GitHubAppCredentialMissingError, match="GITHUB_TOKEN"):
        await github_credential_async(
            contract, "pr_comment", repo="OmniNode-ai/omnimarket", cache=_cache([0.0])
        )


async def test_a_refused_mint_never_switches_to_the_personal_token(
    monkeypatch, tmp_path, caplog
):
    contract = _contract(tmp_path)
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP_REFS})

    def refuse(**_kwargs: object) -> InstallationTokenGrant:
        raise GitHubApiError("example-private-key body", status_code=401)

    monkeypatch.setattr(module, "mint_installation_token_grant", refuse)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(GitHubAppIdentityError, match="HTTP 401") as caught:
        await github_credential_async(
            contract, "pr_comment", repo="OmniNode-ai/omnimarket", cache=_cache([0.0])
        )
    for value in [_PERSONAL, *_APP_REFS.values()]:
        if value.isdigit():
            continue
        assert value not in str(caught.value)
        assert value not in caplog.text
    assert caught.value.__suppress_context__


async def test_a_grant_wider_than_asked_is_refused(monkeypatch, tmp_path):
    contract = _contract(tmp_path)
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP_REFS})
    _mints(
        monkeypatch,
        permissions={"metadata": "read", "pull_requests": "write", "contents": "write"},
    )
    with pytest.raises(GitHubAppIdentityError, match="contents: write"):
        await github_credential_async(
            contract, "pr_comment", repo="OmniNode-ai/omnimarket", cache=_cache([0.0])
        )


async def test_a_non_numeric_installation_id_is_refused(monkeypatch, tmp_path):
    contract = _contract(tmp_path)
    _store(
        monkeypatch,
        {"GITHUB_TOKEN": _PERSONAL, **_APP_REFS, "EXAMPLE_INSTALLATION_ID": "x"},
    )
    _mints(monkeypatch)
    with pytest.raises(GitHubAppIdentityError, match="EXAMPLE_INSTALLATION_ID"):
        await github_credential_async(
            contract, "pr_comment", repo="OmniNode-ai/omnimarket", cache=_cache([0.0])
        )


# --- the cache --------------------------------------------------------------


async def test_cached_token_is_reused_until_the_margin_then_minted_again(
    monkeypatch, tmp_path
):
    contract = _contract(tmp_path)
    seen = _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP_REFS})
    mints = _mints(monkeypatch)
    now = [_EXPIRES_EPOCH - 3600]
    cache = _cache(now)

    async def token() -> str:
        credential = await github_credential_async(
            contract, "pr_comment", repo="OmniNode-ai/omnimarket", cache=cache
        )
        return credential.token.get_secret_value()

    assert await token() == "ghs_test_minted_1"
    lookups_after_first = len(seen)
    now[0] = _EXPIRES_EPOCH - 601
    assert await token() == "ghs_test_minted_1"
    # A fresh cached token is served without reading the store again.
    assert len(seen) == lookups_after_first
    now[0] = _EXPIRES_EPOCH - 600
    assert await token() == "ghs_test_minted_2"
    assert len(mints.calls) == 2


def test_cache_keys_by_repository_when_narrowed(monkeypatch, tmp_path):
    contract = _contract(tmp_path)
    _store(monkeypatch, {"GITHUB_TOKEN": _PERSONAL, **_APP_REFS})
    mints = _mints(monkeypatch)
    cache = _cache([0.0])
    github_credential(
        contract, "pr_comment", repo="OmniNode-ai/omnimarket", cache=cache
    )
    github_credential(
        contract, "pr_comment", repo="OmniNode-ai/omniclaude", cache=cache
    )
    github_credential(
        contract, "pr_comment", repo="OmniNode-ai/omnimarket", cache=cache
    )
    assert [c["repositories"] for c in mints.calls] == [["omnimarket"], ["omniclaude"]]


def test_cache_get_replaces_an_expired_entry() -> None:
    now = [100.0]
    cache = InstallationTokenCache(clock=lambda: now[0])
    first = MintedToken(SecretStr("ghs_test_a"), expires_at=1000.0)
    second = MintedToken(SecretStr("ghs_test_b"), expires_at=5000.0)
    assert cache.get(("k",), lambda: first, 600).get_secret_value() == "ghs_test_a"
    now[0] = 400.0
    assert cache.get(("k",), lambda: second, 600).get_secret_value() == "ghs_test_b"
    assert cache.fresh(("k",), 600) is not None


def test_minted_token_repr_holds_no_token() -> None:
    minted = MintedToken(SecretStr("ghs_test_secret_value"), expires_at=1.0)
    assert "ghs_test_secret_value" not in repr(minted)


# --- quota readings per identity -----------------------------------------------


def _reading(identity: str, remaining: int) -> ModelGithubQuotaReading:
    return ModelGithubQuotaReading.from_response_headers(
        {
            "x-ratelimit-limit": "15000",
            "x-ratelimit-remaining": str(remaining),
            "x-ratelimit-used": str(15000 - remaining),
            "x-ratelimit-reset": "2000000000",
            "x-ratelimit-resource": "core",
        },
        identity=identity,
    )


def test_quota_readings_are_kept_per_identity() -> None:
    readings = GithubQuotaReadings()
    readings.record(_reading("GITHUB_TOKEN", 0))
    readings.record(_reading("onexbot-occ-writer", 14000))
    personal = readings.last("core", "GITHUB_TOKEN")
    app = readings.last("core", "onexbot-occ-writer")
    assert personal is not None
    assert personal.remaining == 0
    assert app is not None
    assert app.remaining == 14000
    assert readings.last("core", "onexbot-pr-reader") is None
