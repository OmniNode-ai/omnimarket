# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_daily_report_check_compute``: check a daily report from one JSON request on stdin.

The request is {"text", "today_steps", "yesterday_steps"}, each step {"environment", "step", "state"}. Exit 0 for a
report the check admits, 1 for one it refuses, 2 for an unreadable request.
"""

from __future__ import annotations

import sys

from pydantic import ValidationError

from omnimarket.nodes.node_daily_report_check_compute.handlers.handler_daily_report_check import (
    HandlerDailyReportCheck,
)
from omnimarket.nodes.node_daily_report_check_compute.models import (
    ModelDailyReportCheckRequest,
)


def main() -> int:
    try:
        request = ModelDailyReportCheckRequest.model_validate_json(
            sys.stdin.buffer.read().decode("utf-8")
        )
    except (ValidationError, UnicodeError, OSError) as error:
        sys.stderr.write(f"DAILY-REPORT-CHECK ERROR: cannot read request: {error}\n")
        return 2
    handler = HandlerDailyReportCheck()
    result = handler.handle(request)
    stream = sys.stdout if result.ok else sys.stderr
    for finding in result.findings:
        stream.write(f"FAIL {finding.rule}: {finding.message}\n")
    for change in result.changes:
        stream.write(
            f"{change.change.upper()} {change.environment} / {change.step}: {change.yesterday or '-'} -> {change.today or '-'}\n"
        )
    stream.write(f"DAILY-REPORT-CHECK {'OK' if result.ok else 'FAIL'}\n")
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
