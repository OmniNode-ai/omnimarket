# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one-screen text form of a work-ledger parity report. Pure."""

from __future__ import annotations

from omnimarket.nodes.node_projection_work_ledger.models.model_work_ledger_parity_report import (
    ModelWorkLedgerParityReport,
)

__all__ = ["text_summary"]


def text_summary(report: ModelWorkLedgerParityReport) -> str:
    """The summary line, up to 50 mismatch lines and the explain line when present."""
    out = (
        f"window {report.window_since:%Y-%m-%dT%H:%M:%SZ}..{report.window_until:%Y-%m-%dT%H:%M:%SZ} "
        f"file_rows={report.file_rows} projection_rows={report.projection_rows} "
        f"unemittable={report.unemittable_rows} entities={report.state_entities_compared} "
        f"state_after_horizon={len(report.state_after_horizon)} "
        f"mismatches={len(report.mismatches)} exact={report.exact} "
        f"text_rows={report.rows_text_compared} relations={report.relations_compared}\n"
    )
    for m in report.mismatches[:50]:
        out += f"  {m.kind.value} {m.key} {m.detail}\n"
    if report.explain is not None:
        e = report.explain
        out += (
            f"explain failure-log={e.failure_log} journal-dead-letter={e.journal_dead_letter} "
            f"journal-pending={e.journal_pending} unexplained={e.unexplained} "
            f"extra-unsequenced={e.extra_unsequenced} extra-sequenced={e.extra_sequenced}\n"
        )
    return out
