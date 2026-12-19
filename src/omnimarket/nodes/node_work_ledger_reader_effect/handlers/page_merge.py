# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One answer from the pages of one open set of the ledger reader."""

from __future__ import annotations

import re

from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    ModelPointAnswer,
)

# The query node's inbox summary line, one per page; a paged inbox sums them.
_INBOX_SUMMARY = re.compile(
    r"^inbox (?P<lane>\S+): (?P<open>\d+) open, (?P<action>\d+) need action "
    r"\(HOLD:(?P<hold>\d+) ask:(?P<ask>\d+)\), (?P<fyi>\d+) FYI, newest=(?P<newest>\S+)$"
)


def merge_pages(
    query: EnumReaderQuery, pages: list[ModelPointAnswer]
) -> ModelPointAnswer:
    """One answer from the pages of one open set: the oldest watermark, every line, and for an
    inbox one summary line summed over the pages' summary lines."""
    if len(pages) == 1:
        return pages[0]
    watermarks = [p.watermark for p in pages if p.watermark is not None]
    lines = [line for p in pages for line in p.lines]
    if query is EnumReaderQuery.INBOX:
        heads = [m for line in lines if (m := _INBOX_SUMMARY.match(line))]
        if len(heads) != len(pages):
            return ModelPointAnswer(error="inbox-page-without-summary-line")
        total = {
            k: sum(int(m[k]) for m in heads)
            for k in ("open", "action", "hold", "ask", "fyi")
        }
        dated = [m["newest"] for m in heads if m["newest"] != "none"]
        summary = (
            f"inbox {heads[0]['lane']}: {total['open']} open, {total['action']} need action "
            f"(HOLD:{total['hold']} ask:{total['ask']}), {total['fyi']} FYI, "
            f"newest={max(dated) if dated else 'none'}"
        )
        lines = [summary, *(line for line in lines if not _INBOX_SUMMARY.match(line))]
    if query in (EnumReaderQuery.ROWS, EnumReaderQuery.ROW_AT):
        # A rows window: the lines are every page's lines in page order, and the query node
        # reports the window total on every page, so the matched count is the first page's,
        # never summed over the pages.
        return ModelPointAnswer(
            lines=tuple(lines),
            matched=pages[0].matched,
            watermark=min(watermarks) if len(watermarks) == len(pages) else None,
        )
    return ModelPointAnswer(
        lines=tuple(lines),
        matched=sum(p.matched for p in pages),
        watermark=min(watermarks) if len(watermarks) == len(pages) else None,
    )
