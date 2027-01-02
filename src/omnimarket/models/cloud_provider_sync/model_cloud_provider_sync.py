# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex CLI and TUI ask about the providers of one cloud environment (OMN-28737)."""

from __future__ import annotations

from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from omnimarket.models.cloud_provider_sync.enum_cloud_sync import (
    EnumCloudSyncStatus,
    EnumCloudSyncWhy,
)
from omnimarket.models.model_contract_section_layering import (
    lay_contract_section_under,
)

__all__ = [
    "ModelCloudKeyYes",
    "ModelCloudProvider",
    "ModelCloudProviderKeySaveRequest",
    "ModelCloudProviderListRequest",
    "ModelCloudProviderListResult",
    "ModelCloudProviderModelsChangeRequest",
    "ModelCloudProviderSyncSettings",
    "ModelCloudRoute",
    "ModelCloudSyncResult",
]

_NODE = "node_cloud_provider_sync_effect"


class _Frozen(BaseModel):
    # hide_input_in_errors: the error of a wrong request would show the key in it.
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class ModelCloudRoute(_Frozen):
    """One of the contract's ``endpoints``."""

    path: str
    method: str
    description: str


class ModelCloudProviderSyncSettings(_Frozen):
    """The contract's ``config`` and its ``endpoints``."""

    enabled: bool
    timeout_seconds: float = Field(gt=0)
    #: For a list of providers on the screen, which must not wait long.
    show_timeout_seconds: float = Field(gt=0)
    read_back_tries: int = Field(ge=1)
    read_back_wait_seconds: float = Field(ge=0)
    #: How long one onex waits for another that writes to the same small file.
    keep_wait_seconds: float = Field(gt=0)
    #: Providers that are an address the person gives, not a hosted service.
    address_providers: frozenset[str]
    routes: dict[str, ModelCloudRoute]

    @model_validator(mode="before")
    @classmethod
    def _from_the_contract(cls, given: dict[str, object]) -> object:
        routes = lay_contract_section_under(_NODE, "endpoints", {})
        return lay_contract_section_under(_NODE, "config", {"routes": routes, **given})


class ModelCloudProviderListRequest(_Frozen):
    #: The name only, dev, staging or prod: the node knows the address.
    environment: str = Field(min_length=1)
    #: The providers set up on this computer, in the order onex shows them.
    here: tuple[str, ...] = ()
    #: A person waits for the answer: each request gets ``show_timeout_seconds``.
    soon: bool = False


class ModelCloudProvider(_Frozen):
    """One provider: on this computer, in the cloud environment, or both."""

    provider: str
    here: bool
    #: None when the cloud's list could not be read.
    in_cloud: bool | None
    #: The cloud's models, first tried first.
    models: tuple[str, ...] = ()
    #: The cloud's name for the stored key, never the key.
    api_key_ref: str | None = None
    version: int | None = None


class ModelCloudProviderListResult(_Frozen):
    environment: str
    #: The account whose list this is, which everyone in it shares, as the cloud names it for
    #: the cloud key in use; None when it did not.
    team: str | None = None
    team_id: UUID | None = None
    providers: tuple[ModelCloudProvider, ...]
    #: Why the cloud's half is missing; None when it was read.
    why: EnumCloudSyncWhy | None = None
    #: Why the account has no name, although the list was read.
    account_why: EnumCloudSyncWhy | None = None
    #: False on a server that lists the providers without their models; None when not known,
    #: because the list was not read or has no key in it.
    models_there: bool | None = None


class ModelCloudKeyYes(_Frozen):
    """The person's yes: to this key, for this account, in this environment, in place of the key
    that the question named.

    No output shows the key, so a yes that was written down cannot be read back: the answer to
    a new key is asked for again.
    """

    provider: str
    environment: str
    #: The account the question named, from the list result: its id, which no one can change.
    team_id: UUID
    #: The ``api_key_ref`` of the account's key that the question said will be replaced, from
    #: the list result; None when it said that there is none. It has no default: the question
    #: has to say one or the other.
    replaces: str | None
    key: SecretStr = Field(exclude=True, repr=False)
    #: Made with the yes. Each save by this yes carries it, so the server of dev keeps one key
    #: for it. A server of 8 December does not read it and can keep the same key twice.
    id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[0-9a-f]{32}$")


class ModelCloudProviderKeySaveRequest(_Frozen):
    environment: str = Field(min_length=1)
    provider: str
    models: tuple[str, ...] = ()
    key: SecretStr = Field(exclude=True, repr=False)
    yes: ModelCloudKeyYes | None = None


class ModelCloudProviderModelsChangeRequest(_Frozen):
    """The whole new list, and the version the old one was read at."""

    environment: str = Field(min_length=1)
    provider: str
    api_key_ref: str = Field(min_length=1)
    models: tuple[str, ...] = Field(min_length=1)
    expected_version: int | None


class ModelCloudSyncResult(_Frozen):
    """How a saved key or a changed list ended."""

    environment: str
    provider: str
    status: EnumCloudSyncStatus
    why: EnumCloudSyncWhy | None = None
    #: The cloud's own reason for a refusal, without the key.
    detail: str = ""
    #: After a changed list: the version it has now.
    version: int | None = None
