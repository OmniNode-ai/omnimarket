# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# unimported-handler-allow: HandlerTimeSavedReport is resolved at boot from handler_routing in contract.yaml, by module path, not by a Python import
"""Narrowed against full pull request runs over a window (operation ``report_time_saved``).

Pure: it groups the rows that ``report_stage_savings`` read for a sample of merged pull requests. A row with no
countable run is listed as unread with its reason and is in no figure.
"""

from __future__ import annotations

import datetime

from omnimarket.nodes.node_test_selection_selector_compute.models.model_test_selection_record import (
    EnumSelectionKind,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_time_saved_report import (
    ModelTimeSavedGroup,
    ModelTimeSavedReport,
    ModelTimeSavedReportRequest,
    ModelTimeSavedRun,
    ModelTimeSavedUnread,
)


class HandlerTimeSavedReport:
    """Holds nothing and reads nothing."""

    def handle(self, request: ModelTimeSavedReportRequest) -> ModelTimeSavedReport:
        merged_at = {pull.pr_number: pull.merged_at for pull in request.pulls}
        rows = sorted(request.rows, key=lambda row: row.pr_number)
        if sorted(merged_at) != [row.pr_number for row in rows]:
            raise ValueError("the rows are not one for each sampled pull request")
        runs: list[ModelTimeSavedRun] = []
        unread: list[ModelTimeSavedUnread] = []
        for row in rows:
            if row.unreadable_reason is not None:
                unread.append(
                    ModelTimeSavedUnread(
                        pr_number=row.pr_number, reason=row.unreadable_reason.value
                    )
                )
                continue
            runs.append(
                ModelTimeSavedRun.model_validate(
                    {
                        "pr_number": row.pr_number,
                        "head_sha": row.head_sha,
                        "merged_at": merged_at[row.pr_number],
                        "run_id": row.run_id,
                        "run_attempt": row.run_attempt,
                        "kind": row.executed_kind,
                        "test_seconds": row.selected_seconds,
                        "ci_minutes": row.ci_minutes,
                    }
                )
            )
        counted = tuple(runs)
        narrowed = ModelTimeSavedGroup.from_runs(counted, EnumSelectionKind.NARROWED)
        return ModelTimeSavedReport(
            repository=request.repository,
            window_days=request.window_days,
            window_start=request.window_end
            - datetime.timedelta(days=request.window_days),
            window_end=request.window_end,
            population_count=request.population_count,
            sample_every=request.sample_every,
            sample_size=len(rows),
            runs=counted,
            unread=tuple(unread),
            narrowed_share_sample_size=len(counted),
            narrowed_share=(
                round(narrowed.sample_size / len(counted), 6) if counted else None
            ),
            narrowed=narrowed,
            full=ModelTimeSavedGroup.from_runs(counted, EnumSelectionKind.FULL_SUITE),
        )
