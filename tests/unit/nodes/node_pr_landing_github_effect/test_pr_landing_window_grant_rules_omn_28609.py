# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two decisions of the grant: may the row be opened, and does the document fit (OMN-28609)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.handlers.pr_landing_window_rules import grant_fit, window_row_step
from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal as Why,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_row_step import (
    EnumPrLandingWindowRowStep as Step,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState as State,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_grant import (
    ModelPrLandingWindowGrant,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
HEAD = "a" * 40


def row(
    number: int, state: State, dispatch: str | None = None
) -> ModelPrLandingWindowRow:
    return ModelPrLandingWindowRow(
        window_number=number,
        state=state,
        repository="o/r",
        pr_node_id="N",
        dispatch_id=dispatch,
    )


ENDED = (State.CLOSED, State.UNSENT, State.RECONCILED)
UNSETTLED = (State.CONSUMED, State.MAY_BE_SENT, State.UNCERTAIN)


def test_row_step_empty_store_opens_number_one_only() -> None:
    assert window_row_step(False, None, 1) == Step.OPEN
    assert window_row_step(False, None, 2) == Why.NUMBER_NOT_NEXT


def test_row_step_a_row_that_does_not_parse_is_not_an_empty_store() -> None:
    assert window_row_step(True, None, 1) == Why.ROW_UNREADABLE
    assert window_row_step(True, None, 2) == Why.ROW_UNREADABLE


def test_row_step_the_same_number_is_kept_only_while_open() -> None:
    assert window_row_step(True, row(3, State.OPEN), 3) == Step.KEEP
    for state in (*ENDED, *UNSETTLED):
        assert window_row_step(True, row(3, state, "d"), 3) == Why.WINDOW_NOT_OPEN


@pytest.mark.parametrize("number", [1, 2, 5, 6])
def test_row_step_a_number_that_is_not_the_next_is_refused(number: int) -> None:
    for state in State:
        assert window_row_step(True, row(3, state), number) == Why.NUMBER_NOT_NEXT


def test_row_step_next_number_after_an_ended_row_replaces_it() -> None:
    for state in ENDED:
        assert window_row_step(True, row(3, state, "d"), 4) == Step.REPLACE


def test_row_step_next_number_retires_an_open_row_without_a_dispatch() -> None:
    assert window_row_step(True, row(3, State.OPEN), 4) == Step.RETIRE
    assert window_row_step(True, row(3, State.OPEN, "d"), 4) == Why.EARLIER_NOT_SETTLED


def test_row_step_next_number_never_replaces_an_unsettled_row() -> None:
    for state in UNSETTLED:
        assert window_row_step(True, row(3, state, "d"), 4) == Why.EARLIER_NOT_SETTLED


def grant(**over: Any) -> ModelPrLandingWindowGrant:
    fields: dict[str, Any] = {
        "window_number": 2,
        "repository": "o/r",
        "pr_number": 7,
        "pr_node_id": "N",
        "head_sha": HEAD,
        "base_ref": "dev",
        "ticket": "OMN-1",
        "method": "SQUASH",
        "expires_at": NOW + timedelta(hours=1),
        "issuer": "person",
        "reason": "one merge",
    }
    fields.update(over)
    return ModelPrLandingWindowGrant.model_validate(fields)


def fit(document: ModelPrLandingWindowGrant | None, **over: Any) -> Why | None:
    asked: dict[str, Any] = {
        "revision_read": 4,
        "revision_asked": 4,
        "window_number": 2,
        "repository": "o/r",
        "pr_number": 7,
        "pr_node_id": "N",
        "head_sha": HEAD,
        "base_ref": "dev",
        "ticket": "OMN-1",
        "method": "SQUASH",
        "now": NOW,
    }
    asked.update(over)
    return grant_fit(document, **asked)


def test_grant_fit_of_the_exact_target() -> None:
    assert fit(grant()) is None


def test_grant_fit_no_grant_before_anything_else() -> None:
    assert fit(None) == Why.NO_GRANT
    assert fit(None, revision_read=5) == Why.NO_GRANT


def test_grant_fit_another_revision_in_either_direction() -> None:
    assert fit(grant(), revision_read=5) == Why.GRANT_CHANGED
    assert fit(grant(), revision_read=3) == Why.GRANT_CHANGED
    assert fit(grant(head_sha="b" * 40), revision_read=5) == Why.GRANT_CHANGED


def test_grant_fit_expiry_is_exclusive() -> None:
    assert fit(grant(expires_at=NOW)) == Why.EXPIRED_GRANT
    assert fit(grant(expires_at=NOW - timedelta(seconds=1))) == Why.EXPIRED_GRANT
    assert fit(grant(expires_at=NOW + timedelta(microseconds=1))) is None


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"window_number": 3}, Why.MISMATCH_WINDOW_NUMBER),
        ({"window_number": 1}, Why.MISMATCH_WINDOW_NUMBER),
        ({"repository": "o/x"}, Why.MISMATCH_REPOSITORY),
        ({"pr_number": 8}, Why.MISMATCH_PR_NUMBER),
        ({"pr_node_id": "M"}, Why.MISMATCH_PR_NODE_ID),
        ({"head_sha": "b" * 40}, Why.MISMATCH_HEAD_SHA),
        ({"base_ref": "main"}, Why.MISMATCH_BASE_REF),
        ({"ticket": "OMN-2"}, Why.MISMATCH_TICKET),
        ({"method": "MERGE"}, Why.MISMATCH_METHOD),
    ],
)
def test_grant_fit_names_each_mismatch(over: dict[str, Any], why: Why) -> None:
    assert fit(grant(), **over) == why


def test_grant_fit_the_first_refusal_in_order() -> None:
    assert fit(grant(expires_at=NOW), window_number=3) == Why.EXPIRED_GRANT
    assert fit(grant(), window_number=3, repository="o/x") == Why.MISMATCH_WINDOW_NUMBER
    assert fit(grant(), pr_number=8, head_sha="b" * 40) == Why.MISMATCH_PR_NUMBER
