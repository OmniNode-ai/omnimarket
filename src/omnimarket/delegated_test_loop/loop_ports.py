# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegated test loop's ports, bound to the real children (OMN-19362,
OMN-19527, OMN-19458).

* prompt   -> node_delegated_test_prompt_compute (pure, in-process)
* delegate -> the sanctioned ``onex`` wrapper, ``onex delegate ...`` with the
              caller's bus and locus flags. Each call writes its own receipt
              under ``<state root>/runs/<run id>/``.
* run      -> the injected ``run_focused`` seam: the focused-run effect called
              in process, or the bus client of node_focused_test_run_effect.
* digest   -> node_pytest_failure_digest_compute (pure, in-process)
* gates    -> node_code_gate_digest_compute (pure, in-process) over the gate
              outputs the focused run carried back
* grade    -> node_delegated_test_control_compute (pure, in-process)

The loop receipt is ``<state root>/runs/<correlation id>/loop_receipt.json``,
with each focused-run receipt beside it under ``focused/``.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.nodes.node_code_gate_digest_compute import (
    EnumCodeGate,
    ModelCodeGateDigestRequest,
    ModelGateToolOutput,
    digest_code_gates,
)
from omnimarket.nodes.node_delegated_test_control_compute import (
    ModelControlGradeRequest,
    grade_control,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator import (
    LoopReceiptExistsError,
    ModelControlVerdict,
    ModelDelegatedTestLoopRequest,
    ModelDelegateReply,
    ModelGateDigestSeam,
    ModelGateToolRun,
    ModelPrompt,
    ModelQuestionBound,
    ModelRunDigest,
    ModelRunReceipt,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator.handlers.handler_whole_question import (
    delegate_reply,
    read_question_bound,
    report_was_cut,
    start_delegate,
)
from omnimarket.nodes.node_delegated_test_prompt_compute import (
    ModelDelegatedTestPromptRequest,
    ModelFailureContext,
    build_prompt_bundle,
)
from omnimarket.nodes.node_overlay_store_read_effect import (
    HandlerCommandLimits as Limits,
)
from omnimarket.nodes.node_push_validation_effect import (
    ModelFocusedTestRunReceipt,
    ModelFocusedTestRunRequest,
    ModelSourceMutation,
)
from omnimarket.nodes.node_push_validation_effect.models.model_focused_test_run_receipt import (
    MAX_JUNIT_BYTES,
)
from omnimarket.nodes.node_pytest_failure_digest_compute import (
    ModelPytestRunReport,
    digest_pytest_run,
)

_HOST_BUSY_BACKOFF_SECONDS = 30
_WHOLE_FAILURE_FIELDS = tuple(
    f for f in ModelRunDigest.model_fields if f.startswith(("whole_", "problem_"))
)

#: The first slice's delegate flags: the delegate orchestrator runs in this
#: process and only the model call leaves the machine.
IN_PROCESS_DELEGATE_FLAGS: tuple[str, ...] = (
    "--bus",
    "inmemory",
    "--locus",
    "in-process",
)


def deployed_lane_delegate_flags(lane: str) -> tuple[str, ...]:
    """Delegate calls go over the bus to the lane's deployed orchestrator."""
    return ("--bus", "kafka", "--lane", lane, "--locus", "deployed-lane")


def _run_subprocess(argv: list[str]) -> subprocess.CompletedProcess[str]:
    timeout = Limits.test_loop().delegate_s
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


class DelegatedTestLoopPorts:
    """Binds the loop orchestrator's ports to the real children.

    ``run_focused`` is the one seam that differs between the two ways the loop
    runs: in process it is the focused-run effect called directly (the first
    slice), and over the bus it is :class:`FocusedRunBusCaller` behind a
    synchronous bridge (OMN-19458). ``delegate_flags`` are the bus and locus
    flags every ``onex delegate`` call carries.
    """

    def __init__(
        self,
        *,
        onex: Path,
        state_root: Path,
        source_clone: Path,
        test_path: str,
        run_focused: Callable[[ModelFocusedTestRunRequest], ModelFocusedTestRunReceipt],
        delegate_flags: tuple[str, ...] = IN_PROCESS_DELEGATE_FLAGS,
        run_delegate: Callable[[list[str]], subprocess.CompletedProcess[str]]
        | None = None,
        sleep: Callable[[float], None] = time.sleep,
        settings_store: ProtocolOverlayStore | None = None,
    ) -> None:
        self._test_path = test_path
        self._onex = onex
        self._state_root = state_root
        self._source_clone = source_clone
        self._run_focused = run_focused
        self._delegate_flags = delegate_flags
        self._run_delegate = run_delegate or _run_subprocess
        self._sleep = sleep
        self._settings_store = settings_store
        self._loop_dir: Path | None = None

    def read_target(self, repo: str, ref: str, path: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self._source_clone), "show", f"{ref}:{path}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def question_bound(self) -> ModelQuestionBound:
        return read_question_bound(self._settings_store)

    def build_prompt(
        self,
        request: ModelDelegatedTestLoopRequest,
        target_excerpt: str,
        previous_test: str,
        last: ModelRunDigest | None,
        gate: ModelGateDigestSeam | None = None,
    ) -> ModelPrompt:
        failure = (
            None
            if last is None
            else ModelFailureContext(
                outcome=last.outcome,
                exception_type=last.exception_type[:200],
                message=last.message,
                frames=last.frames,
                failing_node_id=last.failing_node_id[:500],
                input_cut=last.input_cut,
                **{name: getattr(last, name) for name in _WHOLE_FAILURE_FIELDS},
            )
        )
        bundle = build_prompt_bundle(
            ModelDelegatedTestPromptRequest(
                mode="write" if last is None and gate is None else "repair",
                criterion=request.criterion,
                target_path=request.target_path,
                target_excerpt=target_excerpt,
                test_path=request.test_path,
                previous_test=previous_test,
                failure=failure,
                gate_findings=gate.digest_text if gate is not None else "",
                forbidden_fragments=request.forbidden_fragments,
                whole_gate_findings=(
                    gate.whole_digest_text if gate is not None else None
                ),
                gate_input_cut=gate is not None and gate.input_cut,
                question_max_bytes=request.question_max_bytes,
            )
        )
        return ModelPrompt(
            prompt=bundle.prompt,
            response_contract=bundle.response_contract,
            question_form=bundle.question_form,
            question_form_reason=bundle.question_form_reason,
            today_prompt=bundle.today_prompt,
        )

    def delegate(self, prompt: ModelPrompt, attempt: int) -> ModelDelegateReply:
        argv = [
            str(self._onex),
            "delegate",
            prompt.prompt,
            # The one form that prints a typed receipt envelope: the run id is
            # read from it and from nowhere else (OMN-27608).
            "--json",
            "--task-type",
            "test",
            "--response-contract",
            json.dumps(prompt.response_contract),
            *self._delegate_flags,
            "--state-root",
            str(self._state_root),
        ]
        result, fallback = start_delegate(self._run_delegate, argv, prompt)
        reply = delegate_reply(
            result, self._state_root, self._test_path, self._result_text
        )
        return reply.model_copy(update={"question_fallback": fallback})

    def _result_text(self, run_id: str) -> str:
        path = self._state_root / "runs" / run_id / "result.txt"
        return path.read_text() if path.is_file() else ""

    def run(
        self,
        request: ModelDelegatedTestLoopRequest,
        ref: str,
        ref_role: Literal["fixed", "prefix", "mutation"],
        attempt: int,
        test_source: str,
    ) -> ModelRunReceipt:
        receipt = self._run_focused(
            ModelFocusedTestRunRequest(
                repo=request.repo,
                commit_sha=ref,
                overlay_files={request.test_path: test_source},
                hide_paths=request.hide_paths,
                mutations=tuple(
                    ModelSourceMutation(path=m.path, find=m.find, replace=m.replace)
                    for m in request.mutations
                )
                if ref_role == "mutation"
                else (),
                test_node_id=request.test_path,
                timeout_seconds=request.timeout_seconds,
                correlation_id=request.correlation_id,
                ref_role=ref_role,
                attempt=attempt,
                gate_paths=(
                    (request.test_path,)
                    if request.run_code_gates and ref_role == "fixed"
                    else ()
                ),
            )
        )
        receipt_id = f"{request.correlation_id[:8]}-{ref_role}-a{attempt}"
        if receipt.status.value == "host_busy":
            receipt_id += f"-busy{int(time.time())}"
        if self._loop_dir is not None:
            focused = self._loop_dir / "focused"
            focused.mkdir(exist_ok=True)
            (focused / f"{receipt_id}.json").write_text(
                receipt.model_dump_json(indent=1)
            )
        return ModelRunReceipt(
            receipt_id=receipt_id,
            status=receipt.status.value,
            exit_code=receipt.exit_code,
            junit_xml=receipt.junit_xml,
            junit_truncated=receipt.junit_truncated,
            detail=receipt.detail,
            gate_outputs=tuple(
                ModelGateToolRun(
                    path=g.path, gate=g.gate, exit_code=g.exit_code, output=g.output
                )
                for g in receipt.gate_outputs
            ),
        )

    def digest(self, receipt: ModelRunReceipt) -> ModelRunDigest:
        digest = digest_pytest_run(
            ModelPytestRunReport(
                junit_xml=receipt.junit_xml, exit_code=receipt.exit_code
            )
        )
        return ModelRunDigest(
            receipt_id=receipt.receipt_id,
            receipt_status=receipt.status,
            outcome=digest.outcome.value,
            exception_type=digest.exception_type,
            message=digest.message,
            frames=digest.frames,
            top_frame=digest.top_frame,
            failing_node_id=digest.failing_node_id,
            fingerprint=digest.fingerprint,
            **{name: getattr(digest, name) for name in _WHOLE_FAILURE_FIELDS},
            input_cut=report_was_cut(
                receipt.junit_xml, receipt.junit_truncated, MAX_JUNIT_BYTES
            ),
        )

    def digest_gates(
        self, receipt: ModelRunReceipt, source: str
    ) -> ModelGateDigestSeam:
        digest = digest_code_gates(
            ModelCodeGateDigestRequest(
                path=self._test_path,
                source=source,
                outputs=tuple(
                    ModelGateToolOutput(
                        gate=EnumCodeGate(g.gate),
                        exit_code=g.exit_code,
                        output=g.output,
                    )
                    for g in receipt.gate_outputs
                    if g.path == self._test_path
                ),
            )
        )
        return ModelGateDigestSeam(
            clean=digest.clean,
            infra_error=digest.infra_error,
            finding_count=digest.finding_count,
            digest_text=digest.digest_text,
            fingerprint=digest.fingerprint,
            whole_digest_text=digest.whole_digest_text,
            whole_digest_length=digest.whole_digest_length,
            input_cut=digest.input_at_limit,
        )

    def grade(
        self,
        prefix_outcome: str,
        mutation_outcome: str | None,
        mutation_requested: bool,
        prefix_ref_equals_fixed_ref: bool,
    ) -> ModelControlVerdict:
        grade = grade_control(
            ModelControlGradeRequest(
                fixed_outcome="passed",
                prefix_outcome=prefix_outcome,
                mutation_outcome=mutation_outcome,
                mutation_requested=mutation_requested,
                prefix_ref_equals_fixed_ref=prefix_ref_equals_fixed_ref,
            )
        )
        return ModelControlVerdict(
            status=grade.status.value,
            headline=grade.headline,
            control_ref_role=grade.control_ref_role,
            control_outcome=grade.control_outcome,
        )

    def wait_for_host(self, tries: int) -> None:
        self._sleep(_HOST_BUSY_BACKOFF_SECONDS * tries)

    def claim_loop_receipt(self, loop_run_id: str) -> None:
        loop_dir = self._state_root / "runs" / loop_run_id
        if (loop_dir / "loop_receipt.json").exists():
            raise LoopReceiptExistsError(f"a loop receipt exists for {loop_run_id}")
        loop_dir.mkdir(parents=True, exist_ok=True)
        self._loop_dir = loop_dir

    def write_loop_receipt(self, loop_run_id: str, payload: dict[str, object]) -> None:
        path = self._state_root / "runs" / loop_run_id / "loop_receipt.json"
        path.write_text(json.dumps(payload, indent=1))


__all__ = [
    "IN_PROCESS_DELEGATE_FLAGS",
    "DelegatedTestLoopPorts",
    "deployed_lane_delegate_flags",
]
