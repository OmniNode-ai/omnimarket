# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1: the handler renders the expected report from a recorded day."""

from pathlib import Path

from omnimarket.nodes.node_ci_red_shadow_report_effect.handlers import (
    HandlerCiRedShadowReport,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowReportRequest,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_recorded_day_renders_the_expected_report(
    reporter: HandlerCiRedShadowReport,
    report_request: ModelCiRedShadowReportRequest,
) -> None:
    report = reporter.handle(report_request)
    assert report.markdown == (FIXTURES / "expected_report.md").read_text()
    assert report.status_row == (
        "red-check shadow report 2026-12-05: coverage=3/6 "
        "confident_agreement=1/2 confident_resolved_accuracy=2/2"
    )
    assert [case.link for case in report.changed_cases] == [
        "https://code.example.invalid/example-org/example-repo/pull/2/commits/"
        + f"{2:040d}"
    ]


def test_empty_day_renders_without_a_division(
    reporter: HandlerCiRedShadowReport,
) -> None:
    report = reporter.handle(
        ModelCiRedShadowReportRequest(report_date="2026-12-09", attempts=())
    )
    assert report.eligible == 0
    assert "agreement (all compared rows): 0/0 (n/a)" in report.markdown
