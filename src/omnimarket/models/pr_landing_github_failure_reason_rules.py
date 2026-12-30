# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reason rules of ModelPrLandingGithubFailed (OMN-19826, OMN-23777)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from omnimarket.enums.enum_pr_landing_refusal_detail import is_known_refusal
from omnimarket.enums.enum_pr_landing_withheld_reason import (
    EnumPrLandingWithheldReason,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_failure_reason import (
    EnumPrLandingGithubFailureReason as Reason,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_mode import (
    EnumPrLandingGithubMode,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal,
)

if TYPE_CHECKING:
    from omnimarket.events.pr_landing_github.model_github_pr_state_fact import (
        ModelGithubPrStateFact,
    )


class _FailureFields(Protocol):
    """The fields of ModelPrLandingGithubFailed the rules read."""

    @property
    def operation(self) -> EnumPrLandingGithubOperation: ...
    @property
    def mode(self) -> EnumPrLandingGithubMode: ...
    @property
    def reason(self) -> Reason: ...
    @property
    def head_sha(self) -> str | None: ...
    @property
    def http_status(self) -> int | None: ...
    @property
    def pr_number(self) -> int: ...
    @property
    def detail(self) -> str: ...
    @property
    def pr_state(self) -> ModelGithubPrStateFact | None: ...
    @property
    def quota(self) -> object | None: ...


NO_REQUEST_REASONS = frozenset(
    {
        Reason.LANDING_IDENTITY_NOT_APP,
        Reason.MINTED_PERMISSIONS_INSUFFICIENT,
        Reason.WINDOW_NOT_THIS_CHANGE,
    }
)


def check_failure_reason_rules(f: _FailureFields) -> None:
    """Raise ValueError when a failure's fields do not fit its reason."""
    if f.mode is EnumPrLandingGithubMode.DRY_RUN:
        raise ValueError("dry_run records requests and calls nothing; it cannot fail")
    no_response = f.reason is Reason.TRANSPORT_ERROR
    # OMN-23777: an identity refusal is made before any request, so it has
    # no response, no status and no quota reading behind it either.
    no_request = f.reason in NO_REQUEST_REASONS
    # A window refusal can come before the first request or after several.
    window = f.reason is Reason.WINDOW_REFUSED
    if window:
        EnumPrLandingWindowRefusal(f.detail)
    if f.quota is None and not no_response and not no_request and not window:
        raise ValueError(
            f"a {f.reason.value} failure must carry the header quota reading"
        )
    if f.reason is Reason.QUOTA_FLOOR and f.http_status is not None:
        raise ValueError("a quota_floor refusal made no call and has no http_status")
    if no_response and f.http_status is not None:
        raise ValueError("a transport_error has no http_status")
    if no_request and (f.http_status is not None or f.quota is not None):
        raise ValueError(
            f"a {f.reason.value} refusal made no request and carries neither "
            "an http_status nor a quota reading"
        )
    if f.reason is Reason.WINDOW_NOT_THIS_CHANGE and f.pr_state is not None:
        raise ValueError("window_not_this_change carries no policy read")
    if f.pr_state is not None and f.operation not in (
        EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
        EnumPrLandingGithubOperation.ENQUEUE,
    ):
        raise ValueError("pr_state is only carried by a refused arm or enqueue")
    if (
        f.head_sha is None
        and f.operation is not EnumPrLandingGithubOperation.READ_PR_STATE
    ):
        raise ValueError(f"a {f.operation.value} failure must name its head_sha")
    if f.reason is Reason.GATE_WITHHELD:
        # Only the matching policy read can justify returning to polling.
        state = f.pr_state
        if state is None or (state.pr_number, state.head_sha) != (
            f.pr_number,
            f.head_sha,
        ):
            raise ValueError("gate_withheld needs the policy read for this PR and head")
        if f.detail == EnumPrLandingWithheldReason.WINDOW_NOT_THIS_CHANGE.value:
            raise ValueError("window_not_this_change has a failure reason of its own")
        if not is_known_refusal(f.detail):
            raise ValueError("gate_withheld detail is a known reason and detail")
