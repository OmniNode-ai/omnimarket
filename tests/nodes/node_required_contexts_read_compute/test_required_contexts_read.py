# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read node answers required contexts per repository and branch from the projection (OMN-26316)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_required_contexts_read_compute.handlers.handler_required_contexts_read import (
    HandlerRequiredContextsRead,
    RequiredContextsRefusedError,
)
from omnimarket.nodes.node_required_contexts_read_compute.models import (
    ModelRequiredContextsQuery,
    ModelRequiredContextsRow,
)

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 9, 22, 30, tzinfo=UTC)
ROWS = (
    ModelRequiredContextsRow(
        repo="omnimarket", branch="dev", contexts=("CI Summary",), audited_at=AT
    ),
    ModelRequiredContextsRow(
        repo="omnimarket", branch="main", contexts=("verify / verify",), audited_at=AT
    ),
)


class _Source:
    def read_rows(self) -> tuple[ModelRequiredContextsRow, ...]:
        return ROWS


def test_a_lab_host_with_no_file_gets_the_required_contexts_from_the_projection(
    tmp_path: Path,
) -> None:
    assert not (tmp_path / "required-contexts.json").exists()
    answer = HandlerRequiredContextsRead(_Source()).handle(
        ModelRequiredContextsQuery(repo="omnimarket", branch="dev")
    )
    assert answer.contexts == ("CI Summary",)
    assert answer.audited_at == AT
    assert answer.source == "projection"


def test_an_unknown_repository_refuses_by_name() -> None:
    with pytest.raises(RequiredContextsRefusedError, match="no-such-repo"):
        HandlerRequiredContextsRead(_Source()).handle(
            ModelRequiredContextsQuery(repo="no-such-repo", branch="dev")
        )


def test_an_unknown_branch_of_a_known_repository_refuses_by_repository_and_branch() -> (
    None
):
    with pytest.raises(RequiredContextsRefusedError, match=r"omnimarket.*staging"):
        HandlerRequiredContextsRead(_Source()).handle(
            ModelRequiredContextsQuery(repo="omnimarket", branch="staging")
        )
