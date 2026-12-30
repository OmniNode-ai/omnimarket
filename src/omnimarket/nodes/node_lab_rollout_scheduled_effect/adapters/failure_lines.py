# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lines of a failed command's output that name the failure, for one STATUS row (OMN-28135).

A failed lab update used to record only the first non-empty line of the command's stderr, which for the apply script is
a NOTE about delegation rows; the line that names the failure (``FATAL: ...``) is the last. This keeps the failure
lines instead: the last ``max_lines`` lines that match the contract's marker pattern, or, when none match, the last
``max_lines`` non-empty lines. Every value (the line count, the character bound, the marker, the environment-assignment
mask) is the node contract's ``config.failure_record`` block, never a literal here.

The output is passed through the repository's capture redaction (``scrub_text``) and the contract's environment-assignment
mask BEFORE any line is chosen or cut, so a secret the cut would have split is already gone. The result is one line with
no pipe, so it is valid in a ledger row.
"""

from __future__ import annotations

import re
from functools import lru_cache
from importlib import resources

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_event_emit_effect.redaction import scrub_text

#: The separator between the kept lines in the one-line summary; the contract's block names it too.
_PIPE = "|"


class ModelFailureRecordSettings(BaseModel):
    """The contract's ``config.failure_record`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_lines: int = Field(ge=1)
    max_chars: int = Field(ge=1)
    line_separator: str = Field(min_length=1)
    pipe_replacement: str
    marker_pattern: str = Field(min_length=1)
    env_assignment_pattern: str = Field(min_length=1)
    env_assignment_mask: str = Field(min_length=1)
    truncation_mark: str = Field(min_length=1)


@lru_cache(maxsize=1)
def load_failure_record_settings() -> ModelFailureRecordSettings:
    """The node contract's ``config.failure_record`` block."""
    loaded = yaml.safe_load(
        resources.files("omnimarket.nodes.node_lab_rollout_scheduled_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    return ModelFailureRecordSettings(**loaded["config"]["failure_record"])


def failure_summary(
    text: str, *, settings: ModelFailureRecordSettings | None = None
) -> str:
    """The one-line, pipe-free, redacted, bounded lines of ``text`` that name a failure; empty when ``text`` is blank."""
    block = settings or load_failure_record_settings()
    cleaned, _hits = scrub_text(text)
    cleaned = re.sub(block.env_assignment_pattern, block.env_assignment_mask, cleaned)
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        return ""
    marker = re.compile(block.marker_pattern)
    marked = [ln for ln in lines if marker.search(ln)]
    kept = (marked or lines)[-block.max_lines :]
    one_line = block.line_separator.join(kept).replace(_PIPE, block.pipe_replacement)
    if len(one_line) > block.max_chars:
        # The last lines name the failure, so the cut keeps the end.
        tail = one_line[-(block.max_chars - len(block.truncation_mark)) :]
        one_line = f"{block.truncation_mark}{tail}"
    return one_line


__all__: list[str] = [
    "ModelFailureRecordSettings",
    "failure_summary",
    "load_failure_record_settings",
]
