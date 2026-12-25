# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3: the report names the decider of each row and excludes refused rows from agreement."""

from omnimarket.models.ci_red_shadow import EnumCiRedShadowDecider
from omnimarket.nodes.node_ci_red_shadow_report_effect.handlers import (
    HandlerCiRedShadowReport,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowReportRequest,
)


def test_every_row_names_its_decider(
    reporter: HandlerCiRedShadowReport,
    report_request: ModelCiRedShadowReportRequest,
) -> None:
    report = reporter.handle(report_request)
    assert {r.pr: r.decider for r in report.rows} == {
        1: EnumCiRedShadowDecider.MODEL,
        2: EnumCiRedShadowDecider.MODEL,
        3: EnumCiRedShadowDecider.MODEL,
        4: EnumCiRedShadowDecider.MODEL,
        5: EnumCiRedShadowDecider.REFUSED,
        6: EnumCiRedShadowDecider.NONE,
    }


def test_refused_rows_are_outside_agreement(
    reporter: HandlerCiRedShadowReport,
    report_request: ModelCiRedShadowReportRequest,
) -> None:
    report = reporter.handle(report_request)
    assert report.refused == 1
    assert report.compared == 3
    real_failure = next(c for c in report.by_class if c.label == "real_failure")
    assert (real_failure.compared, real_failure.agreed) == (2, 1)
