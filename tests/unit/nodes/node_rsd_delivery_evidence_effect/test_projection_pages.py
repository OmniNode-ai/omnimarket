# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Counterexamples for a ranked first page and strict timestamp walk."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from omnimarket.models.pr_state.model_pr_state_page_fetch import ModelPrStatePageResult
from omnimarket.models.pr_state.model_pr_state_projection_page import (
    ModelPrStateProjectionPage,
)
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_projection_page import (
    HandlerProjectionPage,
    ProjectionPageError,
)

read_projection_page = HandlerProjectionPage.read_projection_page

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 30, tzinfo=UTC)


def _row(repo: str, age: int = 0) -> ModelPrStateRow:
    return ModelPrStateRow.model_validate(
        {
            "repo": repo,
            "pr_number": 7,
            "state": "open",
            "head_sha": "a" * 40,
            "base": "dev",
            "head_ref": "topic",
            "title": "test",
            "draft": False,
            "author": "writer",
            "author_is_bot": False,
            "labels": (),
            "armed": False,
            "queued": False,
            "watcher_class": "standard",
            "required_verdict": "GREEN",
            "red_contexts": (),
            "pending_contexts": (),
            "ci_read_at": "",
            "merged_at": "",
            "observed_at": _NOW - timedelta(seconds=age),
        }
    )


def _page(*rows: ModelPrStateRow, cut: bool = False) -> ModelPrStatePageResult:
    return ModelPrStatePageResult(
        result=ModelPrStateProjectionPage(
            topic="pr_state",
            rows=rows,
            truncated=cut,
            latest_event_at=_NOW,
            cursor=max(r.observed_at for r in rows).isoformat(),
        )
    )


def _read(*pages: ModelPrStatePageResult) -> ModelPrStateProjectionPage:
    source = Mock()
    source.handle.side_effect = pages
    return read_projection_page(source, "pr_state", "org/project", 7, len(pages))


def test_restart_ranked_cut_and_overlap_walk_boundary() -> None:
    newest, target, tie = _row("another"), _row("project", 2), _row("third", 2)
    source = Mock()
    source.handle.side_effect = [
        _page(newest, cut=True),
        _page(target, cut=True),
        _page(target, tie, newest),
    ]
    page = read_projection_page(source, "pr_state", "org/project", 7, 3)
    assert [c.args[0].since for c in source.handle.call_args_list] == [
        None,
        datetime.min.replace(tzinfo=UTC).isoformat(),
        (target.observed_at - datetime.resolution).isoformat(),
    ]
    assert not page.truncated
    assert page.rows == (newest, _row("org/project", 2), tie)


@pytest.mark.parametrize("qualified", ["org/project", "other/project"])
def test_short_name_conflicts_across_pages(qualified: str) -> None:
    with pytest.raises(ProjectionPageError, match="identity_unread"):
        _read(_page(_row("project"), cut=True), _page(_row(qualified, 5)))


def test_older_row_later_cannot_replace_newer_head() -> None:
    newer = _row("project")
    older = _row("project", 5).model_copy(update={"head_sha": "b" * 40})
    assert _read(_page(newer, cut=True), _page(older)).rows == (_row("org/project"),)


def test_standing_cursor_and_page_bound_refuse() -> None:
    page = _page(_row("project"), cut=True)
    with pytest.raises(ProjectionPageError, match="projection_cursor_stalled"):
        _read(page, page, page)
    with pytest.raises(ProjectionPageError, match="projection_page_limit"):
        _read(page)


def test_malformed_cursor_refuses() -> None:
    page = _page(_row("project"), cut=True)
    malformed = page.result.model_copy(update={"cursor": "yesterday"})
    with pytest.raises(ProjectionPageError, match="projection_cursor_unread"):
        _read(ModelPrStatePageResult(result=malformed))
