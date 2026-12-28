# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Print the report of the start-paper rows given on standard input, one JSON object per line.

A compute node reads no files: the caller pipes the folder in. It prints and nothing else. A line
that is not a row is listed and counted apart, and the exit code is 2; findings never set it.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable

from pydantic import ValidationError

from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_early_summary import (
    HandlerRsdEarlySummary,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    EnumEarlyVerdict,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_summary import (
    ModelEarlyRow,
    ModelEarlySummaryRequest,
)


def main(lines: Iterable[str], handler: HandlerRsdEarlySummary) -> int:
    rows: list[ModelEarlyRow] = []
    unread: list[str] = []
    given = [(number, line) for number, line in enumerate(lines, 1) if line.strip()]
    if not given:
        sys.stderr.write("no rows on standard input\n")
        return 2
    for number, line in given:
        try:
            rows.append(ModelEarlyRow.model_validate_json(line))
        except ValidationError as exc:
            unread.append(f"unread line {number}: {exc.error_count()} faults")
    summary = handler.handle(ModelEarlySummaryRequest(rows=tuple(rows)))
    out = [f"rows given {len(given)}, read {len(rows)}, unread {len(unread)}"]
    out += unread
    for job_class, result in summary.results:
        for f in result.findings:
            line = f"job {result.job_id} [{job_class}] {f.question.value}: "
            line += f"{f.verdict.value} {','.join(f.labels)}".rstrip()
            if f.verdict is EnumEarlyVerdict.NOT_JUDGED and f.reason:
                line += f" - {' '.join(f.reason.split())}"
            out.append(line)
    out += [
        f"sum [{c.job_class}] {c.question} {c.verdict}: {c.jobs} of {c.of}"
        for c in summary.counts
    ]
    sys.stdout.write("\n".join(out) + "\n")
    return 2 if unread else 0
