# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which GitHub identity a call is sent as, and the cached App token it uses (OMN-27927).

GitHub limits the calling identity, not the repository or the plan. A person's
token gets 5,000 REST calls an hour on every plan; an installation token of an
App owned by an Enterprise Cloud organization gets 15,000 per installation. The
gateway's reads and the write effect's pull request writes went out on a
person's token and shared its one bucket with every lab host's ``gh``.

A node declares its choice in its contract's ``github_identity`` block::

    github_identity:
      personal_secret: GITHUB_TOKEN
      refresh_margin_seconds: 600
      app:
        name: onexbot-pr-reader
        app_id_secret: ONEX_PR_READER_APP_ID
        private_key_secret: ONEX_PR_READER_APP_PRIVATE_KEY
        installation_id_secret: ONEX_PR_READER_INSTALLATION_ID
        narrow_to_repository: false
        permissions: {metadata: read, contents: read, ...}
      personal_operations:
        branch_protection: "administration: read"

Every name is a ref declared under the contract's ``secrets`` block; no value
appears in a contract or in code. An operation listed under
``personal_operations`` needs a permission the App does not hold, and the value
names that permission, so the list is also the list of what an organization
owner would grant to move it. Every other operation is sent as the App.

The order of the choice, for an App operation:

* the App's id and key resolve: the installation token is minted (asking for
  exactly ``permissions``, and for one repository when ``narrow_to_repository``)
  and kept in a process cache until less than ``refresh_margin_seconds`` of its
  hour remains. A mint that fails, or a grant wider than asked, raises; it never
  switches to the person's token.
* the App's id or key is absent from the store: the person's token is used and
  the choice says so (``reason=app-refs-absent``), so the code can be installed
  before a runtime is given the App's refs.

No token value is logged, put in an exception, or kept anywhere but the cache.
"""

from __future__ import annotations

import asyncio
import calendar
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from omnimarket.github_api import GitHubApiError
from omnimarket.github_app_auth import (
    GitHubAppCredentialMissingError,
    GitHubAppIdentityError,
)
from omnimarket.inference.secret_store_resolver import (
    SecretStoreConfigurationError,
    resolve_api_key,
    resolve_api_key_async,
)
from omnimarket.nodes.contract_topics import contract_secret_ref, contract_section
from omnimarket.nodes.node_github_git_credential_effect.protocols.github_app_grant import (
    InstallationTokenGrant,
    mint_installation_token_grant,
)

_SECTION = "github_identity"
_LEVEL = {"read": 1, "write": 2}


class EnumGithubIdentity(StrEnum):
    """The identity one call is sent as."""

    APP = "app"
    PERSONAL = "personal"


class ModelGithubAppRefs(BaseModel):
    """One org App: its secret ref names and the permissions every mint asks for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    app_id_secret: str = Field(min_length=1)
    private_key_secret: str = Field(min_length=1)
    installation_id_secret: str = Field(min_length=1)
    narrow_to_repository: bool
    permissions: dict[str, Literal["read", "write"]] = Field(min_length=1)


class ModelGithubIdentityChoice(BaseModel):
    """A node's ``github_identity`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    personal_secret: str = Field(min_length=1)
    refresh_margin_seconds: int = Field(ge=60, le=3000)
    app: ModelGithubAppRefs
    personal_operations: dict[str, str] = Field(default_factory=dict)
    app_proven: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def from_contract(cls, contract_path: Path) -> ModelGithubIdentityChoice:
        return cls.model_validate(contract_section(contract_path, _SECTION))

    def uses_app(self, operation: str) -> bool:
        """True unless ``operation`` needs a permission the App does not hold."""
        return operation not in self.personal_operations


@dataclass(frozen=True, repr=False)
class GithubCredential:
    """The token a call is sent with, and why that identity was chosen.

    ``repr`` is off so the token never reaches a log line through this object.
    """

    token: SecretStr
    identity: EnumGithubIdentity
    reason: str


@dataclass(frozen=True, repr=False)
class MintedToken:
    """One installation token and its expiry in epoch seconds."""

    token: SecretStr
    expires_at: float


class InstallationTokenCache:
    """Installation tokens kept per key until less than a margin of their life remains.

    One lock covers the read and the mint, so concurrent callers that find no
    fresh token wait for one mint instead of each minting their own.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, ...], MintedToken] = {}

    def fresh(self, key: tuple[str, ...], margin_seconds: float) -> SecretStr | None:
        """The cached token of ``key`` when more than ``margin_seconds`` remain."""
        with self._lock:
            return self._fresh_locked(key, margin_seconds)

    def get(
        self,
        key: tuple[str, ...],
        mint: Callable[[], MintedToken],
        margin_seconds: float,
    ) -> SecretStr:
        """The cached token of ``key``, or a new one from ``mint`` that replaces it."""
        with self._lock:
            cached = self._fresh_locked(key, margin_seconds)
            if cached is not None:
                return cached
            minted = mint()
            self._entries[key] = minted
            return minted.token

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def _fresh_locked(
        self, key: tuple[str, ...], margin_seconds: float
    ) -> SecretStr | None:
        entry = self._entries.get(key)
        if entry is None or entry.expires_at - self._clock() <= margin_seconds:
            return None
        return entry.token


TOKEN_CACHE = InstallationTokenCache()


def _expiry_epoch(text: str) -> float:
    try:
        return float(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")))
    except ValueError:
        raise GitHubAppIdentityError(
            "App installation-token exchange returned no readable expires_at"
        ) from None


def _wider_than_asked(
    granted: Mapping[str, str], asked: Mapping[str, str]
) -> list[str]:
    """The granted permissions above what was asked (metadata read is GitHub's floor)."""
    wider: list[str] = []
    for name, level in granted.items():
        want = asked.get(name, "read" if name == "metadata" else "")
        if _LEVEL.get(level, 99) > _LEVEL.get(want, 0):
            wider.append(f"{name}: {level}")
    return sorted(wider)


def _cache_key(app: ModelGithubAppRefs, owner: str, repository: str) -> tuple[str, ...]:
    return (
        app.app_id_secret,
        app.installation_id_secret,
        owner.lower(),
        repository.lower(),
    )


def _scope(app: ModelGithubAppRefs, repo: str | None) -> tuple[str, str]:
    owner, _, name = (repo or "").partition("/")
    if not owner:
        raise ValueError("a GitHub App token needs the repository's owner")
    return owner, (name if app.narrow_to_repository and name else "*")


def _mint_with(
    app: ModelGithubAppRefs,
    *,
    app_id: str,
    private_key: str,
    installation_id: int | None,
    owner: str,
    repository: str,
) -> MintedToken:
    try:
        grant: InstallationTokenGrant = mint_installation_token_grant(
            app_id=app_id,
            private_key_pem=private_key,
            org=owner,
            repositories=None if repository == "*" else [repository],
            permissions=dict(app.permissions),
            private_key_ref=app.private_key_secret,
            installation_id=installation_id,
        )
    except Exception as exc:
        # SDK and HTTP errors may hold response bodies: keep the status only.
        status = exc.status_code if isinstance(exc, GitHubApiError) else None
        raise GitHubAppIdentityError(
            f"the {app.name} installation-token mint for {owner} was refused"
            + (f" (HTTP {status})" if status is not None else "")
            + f"; declared refs {app.app_id_secret}, {app.private_key_secret}, "
            f"{app.installation_id_secret}"
        ) from None
    wider = _wider_than_asked(grant.permissions, app.permissions)
    if wider:
        raise GitHubAppIdentityError(
            f"the {app.name} token was granted more than asked ({', '.join(wider)}); refused"
        )
    return MintedToken(SecretStr(grant.token), _expiry_epoch(grant.expires_at))


def _installation_id(app: ModelGithubAppRefs, value: SecretStr | None) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value.get_secret_value())
    except ValueError:
        parsed = 0
    if parsed < 1:
        raise GitHubAppIdentityError(
            f"{app.installation_id_secret} must be a positive integer installation id"
        )
    return parsed


def _store_refusal(ref: str, exc: Exception) -> GitHubAppCredentialMissingError:
    if isinstance(exc, SecretStoreConfigurationError):
        # Names variables and logical names only, never a value (OMN-16984).
        return GitHubAppCredentialMissingError(
            f"the secret store for declared ref {ref!r} cannot be built here: {exc}"
        )
    # A store or SDK error may carry a secret: drop its text and cause.
    return GitHubAppCredentialMissingError(
        f"secret lookup failed for declared ref {ref!r}"
    )


async def _lookup_async(ref: str) -> SecretStr | None:
    try:
        return await resolve_api_key_async(ref, env_var_fallback=ref, required=False)
    except Exception as exc:
        raise _store_refusal(ref, exc) from None


def _lookup(ref: str) -> SecretStr | None:
    try:
        return resolve_api_key(ref, env_var_fallback=ref, required=False)
    except Exception as exc:
        raise _store_refusal(ref, exc) from None


def _personal(
    contract_path: Path, choice: ModelGithubIdentityChoice, value: SecretStr | None
) -> SecretStr:
    if value is None or not value.get_secret_value():
        ref = contract_secret_ref(contract_path, choice.personal_secret)
        raise GitHubAppCredentialMissingError(
            f"GitHub credential {ref!r} did not resolve from the secret store or environment"
        )
    return value


async def github_credential_async(
    contract_path: Path,
    operation: str,
    *,
    repo: str | None,
    cache: InstallationTokenCache = TOKEN_CACHE,
) -> GithubCredential:
    """The credential ``operation`` on ``repo`` is sent with, from an async boundary.

    Raises:
        GitHubAppCredentialMissingError: no credential the choice allows resolves.
        GitHubAppIdentityError: the App refs resolve but the mint was refused or
            granted more than asked.
    """
    choice = ModelGithubIdentityChoice.from_contract(contract_path)
    if not choice.uses_app(operation):
        ref = contract_secret_ref(contract_path, choice.personal_secret)
        token = _personal(
            contract_path,
            choice,
            await _lookup_async(ref),
        )
        return GithubCredential(
            token,
            EnumGithubIdentity.PERSONAL,
            f"needs {choice.personal_operations[operation]}",
        )
    app = choice.app
    owner, repository = _scope(app, repo)
    key = _cache_key(app, owner, repository)
    cached = cache.fresh(key, choice.refresh_margin_seconds)
    if cached is not None:
        return GithubCredential(cached, EnumGithubIdentity.APP, app.name)
    refs = [
        contract_secret_ref(contract_path, name)
        for name in (
            app.app_id_secret,
            app.private_key_secret,
            app.installation_id_secret,
        )
    ]
    app_id, private_key, installation = [await _lookup_async(ref) for ref in refs]
    if app_id is None or private_key is None:
        ref = contract_secret_ref(contract_path, choice.personal_secret)
        token = _personal(
            contract_path,
            choice,
            await _lookup_async(ref),
        )
        return GithubCredential(token, EnumGithubIdentity.PERSONAL, "app-refs-absent")
    installation_id = _installation_id(app, installation)

    def mint() -> MintedToken:
        return _mint_with(
            app,
            app_id=app_id.get_secret_value(),
            private_key=private_key.get_secret_value(),
            installation_id=installation_id,
            owner=owner,
            repository=repository,
        )

    # The minter is synchronous; keep it off the runtime's event loop.
    token = await asyncio.to_thread(cache.get, key, mint, choice.refresh_margin_seconds)
    return GithubCredential(token, EnumGithubIdentity.APP, app.name)


def github_credential(
    contract_path: Path,
    operation: str,
    *,
    repo: str | None,
    cache: InstallationTokenCache = TOKEN_CACHE,
) -> GithubCredential:
    """The credential ``operation`` on ``repo`` is sent with, from a synchronous CLI."""
    choice = ModelGithubIdentityChoice.from_contract(contract_path)
    personal_ref = contract_secret_ref(contract_path, choice.personal_secret)
    if not choice.uses_app(operation):
        token = _personal(
            contract_path,
            choice,
            _lookup(personal_ref),
        )
        return GithubCredential(
            token,
            EnumGithubIdentity.PERSONAL,
            f"needs {choice.personal_operations[operation]}",
        )
    app = choice.app
    owner, repository = _scope(app, repo)
    key = _cache_key(app, owner, repository)
    cached = cache.fresh(key, choice.refresh_margin_seconds)
    if cached is not None:
        return GithubCredential(cached, EnumGithubIdentity.APP, app.name)
    refs = [
        contract_secret_ref(contract_path, name)
        for name in (
            app.app_id_secret,
            app.private_key_secret,
            app.installation_id_secret,
        )
    ]
    app_id, private_key, installation = [_lookup(ref) for ref in refs]
    if app_id is None or private_key is None:
        token = _personal(
            contract_path,
            choice,
            _lookup(personal_ref),
        )
        return GithubCredential(token, EnumGithubIdentity.PERSONAL, "app-refs-absent")
    installation_id = _installation_id(app, installation)
    token = cache.get(
        key,
        lambda: _mint_with(
            app,
            app_id=app_id.get_secret_value(),
            private_key=private_key.get_secret_value(),
            installation_id=installation_id,
            owner=owner,
            repository=repository,
        ),
        choice.refresh_margin_seconds,
    )
    return GithubCredential(token, EnumGithubIdentity.APP, app.name)


__all__ = [
    "TOKEN_CACHE",
    "EnumGithubIdentity",
    "GithubCredential",
    "InstallationTokenCache",
    "MintedToken",
    "ModelGithubAppRefs",
    "ModelGithubIdentityChoice",
    "github_credential",
    "github_credential_async",
]
