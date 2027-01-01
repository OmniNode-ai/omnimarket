# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one reader-token sentence, refused when the counts behind it are absent."""

from __future__ import annotations

from omnimarket.nodes.node_record_summary_eval_orchestrator.models.model_record_summary_eval_request import (
    ModelSavingsCounts,
)


class ReaderCountsMissingError(ValueError):
    """The summarized-record and token counts were not supplied."""


def build_savings_sentence(counts: ModelSavingsCounts | None) -> str:
    if counts is None:
        raise ReaderCountsMissingError(
            "summarized-record and token counts are absent; no sentence rendered"
        )
    difference = counts.source_tokens - counts.summary_tokens
    scope = f"over {counts.summarized_records} summarized records"
    if difference <= 0:
        return f"The summary uses {-difference} more reader tokens {scope}."
    return f"The summary saves {difference} reader tokens {scope}."
