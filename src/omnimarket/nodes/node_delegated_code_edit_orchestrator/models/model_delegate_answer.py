# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one delegate run left behind, and whether its answer may be acted on (OMN-28661)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelDelegateAnswerRequest(BaseModel):
    """One snapshot of a run: the receipt text, the answer bytes and the live exit code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    #: The correlation id the delegate printed; empty when it printed none.
    correlation_id: str
    #: The process exit of the live call, never one read from the receipt.
    exit_code: int
    receipt_text: str
    result_bytes: bytes


class ModelDelegateAnswerVerdict(BaseModel):
    """Whether the answer acts, the text it acts on, and why not when it does not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    acts: bool
    text: str = ""
    reason: str = ""
    #: The quality checks the run records as refusing the answer; this step does not act on them.
    refused_by: tuple[str, ...] = ()


__all__ = ["ModelDelegateAnswerRequest", "ModelDelegateAnswerVerdict"]
