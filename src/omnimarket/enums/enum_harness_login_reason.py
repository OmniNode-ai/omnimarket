# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Why one credential mode of a Claude harness call gave no login (OMN-22350)."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumHarnessLoginReason(StrEnum):
    """One closed token per credential mode and cause.

    A value carries no label, variable name or free text, and none of the words the
    error sanitizer blanks a message for, so it stays readable on a stored record.
    The API key mode is spelled ``keyed`` for that reason.
    """

    KEYED_LOGIN_UNUSABLE = "keyed_login_unusable"
    KEYED_UNRESOLVED = "keyed_unresolved"
    KEYED_REF_UNDECLARED = "keyed_ref_undeclared"
    KEYED_ROUTE_UNDECLARED = "keyed_route_undeclared"
    KEYED_ENV_REJECTED = "keyed_env_rejected"
    SUBSCRIPTION_LOGIN_UNUSABLE = "subscription_login_unusable"
    SUBSCRIPTION_UNRESOLVED = "subscription_unresolved"
    SUBSCRIPTION_ROUTE_UNDECLARED = "subscription_route_undeclared"
    SUBSCRIPTION_ENV_REJECTED = "subscription_env_rejected"
    POOL_LOGIN_UNUSABLE = "pool_login_unusable"
    POOL_LOGIN_ABSENT = "pool_login_absent"
    POOL_READ_FAILED = "pool_read_failed"
    POOL_LIST_FAILED = "pool_list_failed"
    POOL_EMPTY = "pool_empty"
    POOL_STORE_UNDECLARED = "pool_store_undeclared"
    POOL_ROUTE_UNDECLARED = "pool_route_undeclared"
    POOL_ENV_REJECTED = "pool_env_rejected"
    RUNTIME_DECLARED_SIGNED_OUT = "runtime_declared_signed_out"


__all__: list[str] = ["EnumHarnessLoginReason"]
