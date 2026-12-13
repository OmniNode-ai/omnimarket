# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Check a UTF-8 Slack standup draft from stdin, with an optional fact sheet.

The fact sheet is --facts-json text. With --request, stdin is instead one JSON object {"text", "facts", "today"}, which
carries a fact sheet too large for an argument. --today (YYYY-MM-DD, default today in UTC) is the date a stated date is
judged against. Use --json for a JSON result. Exit 0 for a passing draft, 1 for a failing draft, or 2 for invalid
arguments, invalid UTF-8 input, an invalid date or an unreadable request or fact sheet.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime

from omnimarket.nodes.node_standup_draft_check_compute.container.container_standup_draft_check_compute import (
    create_handler_standup_draft_check,
)
from omnimarket.nodes.node_standup_draft_check_compute.models import (
    ModelStandupDraftCheckRequest,
)


def main(argv: list[str] | None = None) -> int:
    """Read UTF-8 stdin and emit text or JSON with the same exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit one JSON result")
    parser.add_argument(
        "--facts-json", help="JSON fact-sheet text to compare with the draft"
    )
    parser.add_argument(
        "--request",
        action="store_true",
        help='stdin is one JSON object {"text", "facts", "today"}',
    )
    parser.add_argument(
        "--today", help="YYYY-MM-DD to judge dates against (default: today, UTC)"
    )
    args = parser.parse_args(argv)
    try:
        today = (
            date.fromisoformat(args.today) if args.today else datetime.now(UTC).date()
        )
    except ValueError:
        sys.stderr.write("STANDUP-CHECK ERROR: --today must be YYYY-MM-DD\n")
        return 2
    try:
        raw = sys.stdin.buffer.read().decode("utf-8")
    except (OSError, UnicodeError) as error:
        sys.stderr.write(f"STANDUP-CHECK ERROR: cannot read input: {error}\n")
        return 2
    try:
        envelope = json.loads(raw) if args.request else {"text": raw}
        text = envelope["text"]
        facts = envelope.get("facts")
        if args.facts_json is not None:
            facts = json.loads(args.facts_json)
        if envelope.get("today") and not args.today:
            today = date.fromisoformat(envelope["today"])
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        sys.stderr.write(f"STANDUP-CHECK ERROR: cannot read facts: {error}\n")
        return 2
    given = args.facts_json is not None or facts is not None
    result = create_handler_standup_draft_check().handle(
        ModelStandupDraftCheckRequest(
            text=text,
            facts=facts if isinstance(facts, dict) else None,
            today=today.isoformat(),
        )
    )
    warnings = result.warnings
    if args.json:
        data = result.model_dump(mode="json", exclude={"warnings"})
        if given or warnings:
            data["warnings"] = warnings
        sys.stdout.write(json.dumps(data) + "\n")
    else:
        stream = sys.stdout if result.ok else sys.stderr
        for finding in result.findings:
            stream.write(f"FAIL {finding.rule}: {finding.message}\n")
        for warning in warnings:
            stream.write(warning + "\n")
        status = "OK" if result.ok else "FAIL"
        stream.write(
            f"STANDUP-CHECK {status} words={result.words} themes={result.themes} links={result.links} refs={result.refs}\n"
        )
    return 0 if result.ok else 1
