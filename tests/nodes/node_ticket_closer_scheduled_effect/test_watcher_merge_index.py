# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Candidates come from the PR watcher's merges, not lane text (OMN-26878)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.watcher_merge_index import (
    WatcherMergeIndex,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 4, 1, 0, tzinfo=UTC)


def _state(path: Path, merges: dict[str, dict[str, str]], **over: object) -> Path:
    scope = load_scope_overlay()
    body = {
        "schema": scope.watcher_state_schema,
        "repos": {},
        "prs": {},
        "last_tick": "2026-12-04T00:59:00Z",
        "last_full_resync": "2026-12-04T00:30:00Z",
        "merges": merges,
        **over,
    }
    path.write_text(json.dumps(body))
    return path


def _index(path: Path) -> WatcherMergeIndex:
    return WatcherMergeIndex(path, load_scope_overlay(), lambda: NOW)


def test_merged_after_lane_end_ticket_is_listed_from_watcher_merges_deduped(
    tmp_path: Path,
) -> None:
    path = _state(
        tmp_path / "state.json",
        {
            "r#1": {"title": "fix(OMN-26811): a", "merged_at": "2026-12-03T10:00:00Z"},
            "r#2": {"title": "fix(OMN-26811): b", "merged_at": "2026-12-03T11:00:00Z"},
            "r#3": {"title": "no ticket here", "merged_at": "2026-12-03T11:00:00Z"},
            "r#4": {"title": "old (OMN-1)", "merged_at": "2026-11-01T11:00:00Z"},
        },
    )
    assert _index(path).contract_ids() == frozenset({"OMN-26811"})


def test_stale_or_missing_state_lists_nothing_so_the_source_reads_unread(
    tmp_path: Path,
) -> None:
    stale = _state(
        tmp_path / "s.json",
        {"r#1": {"title": "OMN-5", "merged_at": "2026-12-03T10:00:00Z"}},
        last_tick="2026-12-01T00:00:00Z",
    )
    assert _index(stale).contract_ids() == frozenset()
    assert _index(tmp_path / "absent.json").contract_ids() == frozenset()


def test_dev_dry_run_2026_12_03_merges_name_tickets_lane_text_never_offered(
    tmp_path: Path,
) -> None:
    """Merges the watcher recorded on 2026-12-03 (verbatim titles) name their tickets."""
    path = _state(
        tmp_path / "state.json",
        {
            "omnibase_core#2354": {
                "title": "feat(OMN-25070): omnibase-core stops declaring onex and omni-agent",
                "merged_at": "2026-12-03T01:59:02Z",
            },
            "omnibase_core#2406": {
                "title": "OMN-26518: get_command resolves internal command groups; only the listing hides them",
                "merged_at": "2026-12-03T07:11:40Z",
            },
            "omnibase_core#2408": {
                "title": "OMN-26715: launch integration branch tracking PR (parent of stacked PRs)",
                "merged_at": "2026-12-03T19:49:52Z",
            },
        },
    )
    assert _index(path).contract_ids() == frozenset(
        {"OMN-25070", "OMN-26518", "OMN-26715"}
    )
