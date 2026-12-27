# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Count the findings of many jobs, each with its own denominator (OMN-28584).

A job with two findings on one question is counted under each, so the counts of a class are never
added up.
"""

from __future__ import annotations

from collections import Counter

from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    ModelEarlyCheckResult,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_summary import (
    ModelEarlyCount,
    ModelEarlyRow,
    ModelEarlySummary,
    ModelEarlySummaryRequest,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.early_rules import (
    check_early,
)


def judge_row(row: ModelEarlyRow) -> ModelEarlyCheckResult:
    """The verdicts of a row come from its papers alone."""
    return check_early(row.papers)


class HandlerRsdEarlySummary:
    def handle(self, request: ModelEarlySummaryRequest) -> ModelEarlySummary:
        results = tuple((row.job_class, judge_row(row)) for row in request.rows)
        jobs = Counter(job_class for job_class, _ in results)
        counted = Counter(
            key
            for job_class, result in results
            for key in {
                (job_class, f.question.value, f.verdict.value) for f in result.findings
            }
        )
        return ModelEarlySummary(
            results=results,
            counts=tuple(
                ModelEarlyCount(
                    job_class=job_class,
                    question=question,
                    verdict=verdict,
                    jobs=count,
                    of=jobs[job_class],
                )
                for (job_class, question, verdict), count in sorted(counted.items())
            ),
        )
