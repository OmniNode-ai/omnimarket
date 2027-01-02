# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The loop's steps around a whole repair question (OMN-28665).

The stored bound, the one fallback when a whole question is too long to start a
delegate with, what a delegate run replied, and whether a test report was cut.
"""

from __future__ import annotations

import errno
import subprocess
from collections.abc import Callable
from pathlib import Path

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator.handlers.delegate_receipt import (
    delegate_run,
    delegate_usage,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator.handlers.reply_parser import (
    parse_test_reply,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator.models.model_delegated_test_loop import (
    ModelDelegatedTestLoopRequest,
    ModelDelegateReply,
    ModelLoopSettings,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator.protocols.protocol_delegated_test_loop_ports import (
    ModelPrompt,
    ModelQuestionBound,
)

#: The settings record that holds the bound on a whole repair question.
LOOP_SETTINGS_OVERLAY_ID = "node_delegated_test_loop_orchestrator"


def read_question_bound(store: ProtocolOverlayStore | None) -> ModelQuestionBound:
    """The stored bound; unset and unreadable are told apart and both give none."""
    try:
        setting = load_store_setting(
            LOOP_SETTINGS_OVERLAY_ID, ModelLoopSettings, store=store
        )
    except NodeOverlayNotFoundError:
        return ModelQuestionBound(reason="bound_unset")
    except NodeOverlayError:
        return ModelQuestionBound(reason="bound_unreadable")
    if setting.question_max_bytes is None:
        return ModelQuestionBound(reason="bound_unset")
    return ModelQuestionBound(max_bytes=setting.question_max_bytes)


class HandlerWholeQuestion:
    """COMPUTE of the loop: the bound a run's repair questions are held to."""

    def handle(self, request: ModelDelegatedTestLoopRequest) -> ModelQuestionBound:
        """The bound in the declared store; the request selects no other record."""
        return read_question_bound(None)


def start_delegate(
    run_delegate: Callable[[list[str]], subprocess.CompletedProcess[str]],
    argv: list[str],
    prompt: ModelPrompt,
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run ``onex delegate``; (result, why the old question was sent after all).

    A whole question too long for one argument starts no delegate, so the old
    question is tried once. A second failure, or any other, goes up as before.
    """
    try:
        return run_delegate(argv), ""
    except OSError as exc:
        if exc.errno != errno.E2BIG or prompt.today_prompt is None:
            raise
        retried = [prompt.today_prompt if a == prompt.prompt else a for a in argv]
        return run_delegate(retried), "argument_too_long"


def report_was_cut(junit_xml: str, truncated: bool, limit: int) -> bool:
    """The receipt's own flag, or a report that reached the byte limit."""
    return truncated or len(junit_xml.encode("utf-8")) >= limit


def delegate_reply(
    result: subprocess.CompletedProcess[str],
    state_root: Path,
    test_path: str,
    result_text: Callable[[str], str],
) -> ModelDelegateReply:
    """What one delegate run replied, judged by its own receipt.

    ``result_text`` gives the answer of one run id; the caller's adapter reads it.
    """
    run = delegate_run(result.stdout, result.stderr, state_root)
    run_id = run.run_id
    if run.problem:
        # No verifiable run, or a receipt that is not that run's own: nothing
        # under runs/ is read, and the loop is told why.
        exited = (
            f"onex delegate exited {result.returncode}: {result.stderr[-300:]}; "
            if result.returncode != 0
            else ""
        )
        return ModelDelegateReply(
            run_id=run_id, ok=False, invalid_reason=f"{exited}{run.problem}"
        )
    model, tokens_in, tokens_out = delegate_usage(run.receipt)
    if result.returncode != 0 or run.outcome:
        # A failed run (a gate veto, an exhausted ladder, a timeout) can still
        # leave a result.txt, so a run that did not end in success is never
        # parsed as an answer, whatever that file holds.
        ended = [f"onex delegate exited {result.returncode}"]
        if result.stderr:
            ended[0] += f": {result.stderr[-300:].rstrip()}"
        if run.outcome:
            ended.append(run.outcome)
        return ModelDelegateReply(
            run_id=run_id,
            ok=False,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            model=model,
            invalid_reason="; ".join(ended),
        )
    source, reason = parse_test_reply(result_text(run_id), test_path)
    return ModelDelegateReply(
        run_id=run_id,
        ok=not reason,
        test_source=source,
        invalid_reason=reason,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        model=model,
    )


__all__ = [
    "LOOP_SETTINGS_OVERLAY_ID",
    "HandlerWholeQuestion",
    "delegate_reply",
    "read_question_bound",
    "report_was_cut",
    "start_delegate",
]
