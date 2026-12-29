# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seams the delegated test loop sequences (OMN-19362).

One port per child: the prompt compute (T5), the delegate call, the focused
run effect (T3), the failure digest compute (T4), the control grading compute
(T5), and the loop receipt store. The orchestrator owns the order and every
decision; a port only does its one step. Tests drive the orchestrator with fake
ports; the in-process runner (``scripts/dtl/run_delegated_test_loop.py``) binds
them to the real children.
"""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_delegated_test_loop_orchestrator.models.model_delegated_test_loop import (
    ModelControlVerdict,
    ModelDelegatedTestLoopRequest,
    ModelDelegateReply,
    ModelGateDigestSeam,
    ModelRunDigest,
)


class LoopReceiptExistsError(RuntimeError):
    """A loop receipt already exists for this correlation id: a rerun is refused."""


class ModelPrompt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt: str
    response_contract: dict[str, object]
    # OMN-28665: which form the question took and why; "" when there was no
    # choice to make. ``today_prompt`` is the fallback for a whole question.
    question_form: str = Field(default="", exclude=True)
    question_form_reason: str = Field(default="", exclude=True)
    today_prompt: str | None = Field(default=None, exclude=True)


class ModelQuestionBound(BaseModel):
    """The stored bound on a whole question, or why there is none (OMN-28665)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_bytes: int | None = None
    reason: str = ""


class ModelGateToolRun(BaseModel):
    """One repository gate over one file, as the focused run reported it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    gate: str
    exit_code: int | None = None
    output: str = ""


class ModelRunReceipt(BaseModel):
    """The part of a focused-run receipt the loop needs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    receipt_id: str
    status: Literal["completed", "host_busy", "infra_error"]
    exit_code: int | None
    junit_xml: str
    junit_truncated: bool = Field(default=False, exclude=True)
    detail: str = ""
    gate_outputs: tuple[ModelGateToolRun, ...] = ()


@runtime_checkable
class ProtocolQuestionBoundSource(Protocol):
    """Ports that can read the bound on a whole question (OMN-28665).

    Ports without it, such as those that replay a receipt, give no bound, so
    every question takes the form of before.
    """

    def question_bound(self) -> ModelQuestionBound:
        """The stored bound on a whole question, read once per run."""
        ...


@runtime_checkable
class ProtocolDelegatedTestLoopPorts(Protocol):
    def read_target(self, repo: str, ref: str, path: str) -> str: ...

    def build_prompt(
        self,
        request: ModelDelegatedTestLoopRequest,
        target_excerpt: str,
        previous_test: str,
        last: ModelRunDigest | None,
        gate: ModelGateDigestSeam | None = None,
    ) -> ModelPrompt:
        """RAISE ValueError when the bundle carries a forbidden fragment.

        ``gate`` is set only for the one gate repair (OMN-19527): the previous
        test passed and ``gate.digest_text`` is what the gates refused.
        """
        ...

    def delegate(self, prompt: ModelPrompt, attempt: int) -> ModelDelegateReply: ...

    def run(
        self,
        request: ModelDelegatedTestLoopRequest,
        ref: str,
        ref_role: Literal["fixed", "prefix", "mutation"],
        attempt: int,
        test_source: str,
    ) -> ModelRunReceipt: ...

    def digest(self, receipt: ModelRunReceipt) -> ModelRunDigest: ...

    def digest_gates(
        self, receipt: ModelRunReceipt, source: str
    ) -> ModelGateDigestSeam:
        """The code gate digest of ``receipt.gate_outputs`` over ``source``."""
        ...

    def grade(
        self,
        prefix_outcome: str,
        mutation_outcome: str | None,
        mutation_requested: bool,
        prefix_ref_equals_fixed_ref: bool,
    ) -> ModelControlVerdict: ...

    def wait_for_host(self, tries: int) -> None:
        """Back off before retrying a run the host refused as busy."""
        ...

    def claim_loop_receipt(self, loop_run_id: str) -> None:
        """RAISE LoopReceiptExistsError when a receipt for this id exists."""
        ...

    def write_loop_receipt(
        self, loop_run_id: str, payload: dict[str, object]
    ) -> None: ...


__all__ = [
    "LoopReceiptExistsError",
    "ModelGateToolRun",
    "ModelPrompt",
    "ModelQuestionBound",
    "ModelRunReceipt",
    "ProtocolDelegatedTestLoopPorts",
    "ProtocolQuestionBoundSource",
]
