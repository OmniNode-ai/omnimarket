# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""An unbound rollup cannot justify a repair."""

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.events.pr_state import EnumPrState
from omnimarket.models.pr_state.model_pr_state_page_fetch import (
    ModelPrStatePageRequest,
    ModelPrStatePageResult,
)
from omnimarket.models.pr_state.model_pr_state_projection_page import (
    ModelPrStateProjectionPage,
)
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.pr_state.model_pr_state_read_request import (
    ModelPrStateReadRequest,
)
from omnimarket.models.pr_state.model_pr_state_read_result import (
    ModelPrStateReadFresh,
    ModelPrStateReadResult,
    ModelPrStateReadStale,
)
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    ProjectionRead,
    consistent_rollup,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_required_rollup import (
    ModelRequiredRollup,
)

pytestmark = pytest.mark.unit


def _row() -> ModelPrStateRow:
    return ModelPrStateRow(
        repo="org/project",
        pr_number=9,
        state=EnumPrState.OPEN,
        head_sha="a" * 40,
        base="dev",
        head_ref="topic",
        title="Subject",
        draft=True,
        author="writer",
        author_is_bot=False,
        labels=(),
        armed=False,
        queued=False,
        watcher_class="checked",
        required_verdict="RED",
        red_contexts=("test",),
        pending_contexts=("lint", "style"),
        ci_read_at="2026-12-30T10:00:00Z",
        merged_at="",
        observed_at=datetime(2026, 12, 30, 10, tzinfo=UTC),
    )


def test_rollup_requires_matching_identity_and_distinct_pending_names() -> None:
    row = _row()
    ci = ModelRequiredRollup(
        required_names=("test", "lint", "style"),
        pending_names=("lint", "style"),
        repo=row.repo,
        pr_number=9,
        overall="red",
        total=3,
        passed=0,
        failed=1,
        pending=2,
        failing_contexts=["test"],
    )
    assert consistent_rollup(ci, row)
    assert not consistent_rollup(ci.model_copy(update={"pr_number": 10}), row)
    for names in [("lint", "lint"), ("lint", "test"), ("lint", " ")]:
        assert not consistent_rollup(
            ci, row.model_copy(update={"pending_contexts": names})
        )


class _Source:
    def __init__(self, *rows: ModelPrStateRow) -> None:
        self.rows = rows
        self.latest_event_at: datetime | None = max(row.observed_at for row in rows)
        self.reads = 0

    def handle(self, request: ModelPrStatePageRequest) -> ModelPrStatePageResult:
        self.reads += 1
        return ModelPrStatePageResult(
            result=ModelPrStateProjectionPage(
                topic=request.topic,
                rows=self.rows,
                latest_event_at=self.latest_event_at,
                truncated=False,
            )
        )


class _Judge:
    def handle(self, request: ModelPrStateReadRequest) -> ModelPrStateReadResult:
        assert request.head_sha is None
        return ModelPrStateReadResult(
            result=ModelPrStateReadFresh(row=request.page.rows[0], row_age_seconds=0)
        )


def _policy() -> ModelPrStateReadPolicy:
    return ModelPrStateReadPolicy(
        projection_topic="pr_state",
        max_row_age_seconds=60,
        wait_poll_seconds=1,
        terminal_verdicts=("GREEN", "RED"),
        terminal_states=(),
    )


def test_projection_keeps_independent_head_and_rejects_simultaneous_heads() -> None:
    row = _row()
    source = _Source(row)
    reader = ProjectionRead(
        source, _Judge(), _policy(), lambda: row.observed_at, max_pages=1
    )
    assert reader.read(row.repo, row.pr_number) == row
    assert source.reads == 1
    other = row.model_copy(update={"head_sha": "b" * 40})
    ambiguous = _Source(row, other)
    with pytest.raises(ValueError, match="ambiguous_projection"):
        ProjectionRead(
            ambiguous, _Judge(), _policy(), lambda: row.observed_at, max_pages=1
        ).read(row.repo, row.pr_number)
    assert ambiguous.reads == 1


def test_short_repository_requires_one_unambiguous_subject() -> None:
    row = _row()
    short = row.model_copy(update={"repo": "project"})
    source = _Source(short)
    reader = ProjectionRead(
        source, _Judge(), _policy(), lambda: row.observed_at, max_pages=1
    )
    assert reader.read(row.repo, row.pr_number) == row
    source.rows = (short, row.model_copy(update={"repo": "other/project"}))
    with pytest.raises(ValueError, match="identity_unread"):
        reader.read(row.repo, row.pr_number)


def test_recent_page_can_carry_an_unchanged_old_row() -> None:
    row = _row()
    now = row.observed_at + timedelta(hours=1)
    current = row.model_copy(update={"pr_number": 300, "observed_at": now})

    class Stale:
        def handle(self, request: ModelPrStateReadRequest) -> ModelPrStateReadResult:
            return ModelPrStateReadResult(
                result=ModelPrStateReadStale(
                    repo=request.repo,
                    pr_number=request.pr_number,
                    observed_at=row.observed_at,
                    row_age_seconds=3600,
                    max_row_age_seconds=60,
                )
            )

    source = _Source(row, current)
    reader = ProjectionRead(source, Stale(), _policy(), lambda: now, max_pages=1)
    assert reader.read(row.repo, row.pr_number) == row
    source.rows = (row,)
    assert reader.read(row.repo, row.pr_number) == row
    source.latest_event_at = None
    with pytest.raises(ValueError, match="projection_time_unread"):
        reader.read(row.repo, row.pr_number)
    source.rows = (row, current)
    source.latest_event_at = row.observed_at
    with pytest.raises(ValueError, match="projection_page_stale"):
        reader.read(row.repo, row.pr_number)
