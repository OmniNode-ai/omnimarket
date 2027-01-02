# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why a cloud task that ran has failed, and the line that says it (OMN-27629 AC7)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass as Shared,
)

__all__ = [
    "EnumCloudFailureCause",
    "ModelCloudFailureCause",
    "ModelCloudFailureCauseRequest",
]


class EnumCloudFailureCause(StrEnum):
    """What onex can say of a failed cloud run: the values of ``failure_cause`` in
    ``onex cloud delegate --json``. All but two are values of the shared
    ``EnumDelegationFailureClass``."""

    PROVIDER_CREDENTIAL_MISSING = Shared.PROVIDER_CREDENTIAL_MISSING.value
    PROVIDER_AUTH_FAILED = Shared.PROVIDER_AUTH_FAILED.value
    PROVIDER_MODEL_NOT_FOUND = Shared.PROVIDER_MODEL_NOT_FOUND.value
    PROVIDER_BILLING = Shared.PROVIDER_BILLING.value
    PROVIDER_ACCOUNT_REFUSED = Shared.PROVIDER_ACCOUNT_REFUSED.value
    RATE_LIMITED = Shared.RATE_LIMITED.value
    # the same, and the receipt says that the key was not the team's own
    RATE_LIMITED_OTHER_KEY = "rate_limited_other_key"
    # the team's own server cannot be reached from the cloud (OMN-28737)
    SERVER_ADDRESS_NOT_PUBLIC = "server_address_not_public"
    TIMEOUT = Shared.TIMEOUT.value
    QUALITY_GATE_FAILED = Shared.QUALITY_GATE_FAILED.value
    UNKNOWN = Shared.UNKNOWN.value


class ModelCloudFailureCauseRequest(BaseModel):
    """What is known of a failed cloud run.

    ``code``, ``reason`` and ``key_owner`` are the receipt's ``terminal_failure_code``,
    ``terminal_failure_reason`` and ``credential_source``. ``stated`` is the cause that
    ``onex cloud delegate --json`` already found; the TUI and the Claude Code hook read it
    from that document, so any of the four can hold anything. ``answer_shown`` is true
    when the text of the failed run stands above the line. ``whole_receipt`` is false for
    that document: it does not say whose key it was. ``own_gateway`` is true when the task
    went to an address that a person typed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    where: str
    run: str
    code: object = None
    reason: object = None
    key_owner: object = None
    stated: object = None
    answer_shown: bool = False
    whole_receipt: bool = True
    own_gateway: bool = False


class ModelCloudFailureCause(BaseModel):
    """The cause onex found, and the one line to show. ``turns_cloud_off``: the provider
    refused the team's key, so no cloud task can run until the person adds a new one.
    ``runs_here``: nothing ran at a provider, so the Claude Code hook runs the task on this
    computer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cause: EnumCloudFailureCause
    line: str
    turns_cloud_off: bool = False
    runs_here: bool = False
