# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily report check: a known-good report is admitted, known-bad ones are refused (OMN-26999).

The report leads with the milestone, names every customer-path step on today's reading against yesterday's,
and never carries the beta board's count as a readiness measure (operator rulings 2026-12-06 and 2026-12-08).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_daily_report_check_compute.handlers.handler_daily_report_check import (
    HandlerDailyReportCheck,
)
from omnimarket.nodes.node_daily_report_check_compute.models import (
    ModelDailyPathStep,
    ModelDailyReportCheckRequest,
    ModelDailyReportCheckResult,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"
ENV = "cloud dev"


def _steps(sign_in: str) -> tuple[ModelDailyPathStep, ...]:
    return (
        ModelDailyPathStep(environment=ENV, step="sign-in", state=sign_in),
        ModelDailyPathStep(environment=ENV, step="gateway health", state="pass"),
        ModelDailyPathStep(environment=ENV, step="run a workflow", state="unread"),
    )


def _check(
    name: str,
    *,
    yesterday: tuple[ModelDailyPathStep, ...] | None = None,
    today: tuple[ModelDailyPathStep, ...] | None = None,
) -> ModelDailyReportCheckResult:
    return HandlerDailyReportCheck().handle(
        ModelDailyReportCheckRequest(
            text=(FIXTURES / name).read_text(),
            today_steps=today if today is not None else _steps("pass"),
            yesterday_steps=yesterday if yesterday is not None else _steps("fail"),
        )
    )


def _rules(result: ModelDailyReportCheckResult) -> set[str]:
    return {finding.rule for finding in result.findings}


def test_known_good_report_is_admitted() -> None:
    result = _check("pass_daily.md")
    assert result.ok, result.findings


def test_diff_names_the_step_that_got_better() -> None:
    result = _check("pass_daily.md")
    changes = {(c.environment, c.step): c.change for c in result.changes}
    assert changes[(ENV, "sign-in")] == "improved"
    assert changes[(ENV, "gateway health")] == "same"
    assert changes[(ENV, "run a workflow")] == "same"


def test_diff_names_a_regression() -> None:
    result = _check("pass_daily.md", yesterday=_steps("pass"), today=_steps("fail"))
    assert {c.change for c in result.changes if c.step == "sign-in"} == {"regressed"}


def test_beta_board_count_as_readiness_is_refused() -> None:
    result = _check("fail_beta_board_count.md")
    assert not result.ok
    assert "beta_board_count" in _rules(result)


def test_report_with_no_day_comparison_is_refused() -> None:
    result = _check("fail_no_comparison.md")
    assert not result.ok
    assert "day_comparison" in _rules(result)


def test_report_not_leading_with_the_milestone_is_refused() -> None:
    text = "Merged 12 changes today.\n" + (FIXTURES / "pass_daily.md").read_text()
    result = HandlerDailyReportCheck().handle(
        ModelDailyReportCheckRequest(
            text=text, today_steps=_steps("pass"), yesterday_steps=_steps("fail")
        )
    )
    assert "milestone_first" in _rules(result)


def test_report_with_no_step_scores_is_refused() -> None:
    result = HandlerDailyReportCheck().handle(
        ModelDailyReportCheckRequest(
            text=(FIXTURES / "pass_daily.md").read_text(),
            today_steps=(),
            yesterday_steps=_steps("fail"),
        )
    )
    assert "no_step_scores" in _rules(result)


def test_every_step_of_today_must_be_named() -> None:
    text = "Milestone: cloud dev fails at sign-in.\nSign-in on cloud dev works today, failing yesterday.\n"
    result = HandlerDailyReportCheck().handle(
        ModelDailyReportCheckRequest(
            text=text, today_steps=_steps("pass"), yesterday_steps=_steps("fail")
        )
    )
    assert "step_missing" in _rules(result)
