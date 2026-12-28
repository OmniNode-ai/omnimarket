# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2: a record with no controller decision is pending, never agreement or disagreement."""

from omnimarket.nodes.node_ci_red_shadow_report_effect.handlers import (
    HandlerCiRedShadowReport,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    EnumCiRedShadowRowStatus,
    ModelCiRedShadowReportRequest,
)


def test_record_without_a_controller_decision_is_pending(
    reporter: HandlerCiRedShadowReport,
    report_request: ModelCiRedShadowReportRequest,
) -> None:
    report = reporter.handle(report_request)
    pending = [r for r in report.rows if r.pr == 4]
    assert [r.status for r in pending] == [EnumCiRedShadowRowStatus.PENDING]
    assert report.pending == 1
    assert report.agreed + report.disagreed == report.compared == 3


def test_records_with_no_snapshot_row_at_all_are_pending(
    reporter: HandlerCiRedShadowReport,
) -> None:
    report = reporter.handle(
        ModelCiRedShadowReportRequest(report_date="2026-12-05", attempts=())
    )
    assert report.pending == 5
    assert (report.agreed, report.disagreed, report.compared) == (0, 0, 0)
    assert report.changed_cases == ()
