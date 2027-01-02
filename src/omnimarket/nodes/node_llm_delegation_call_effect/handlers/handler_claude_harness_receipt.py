# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Parse the final Claude Code result, preserving only measured usage and safe refusal facts."""

from __future__ import annotations

import contextlib
import json
import re
from decimal import Decimal, InvalidOperation
from functools import cache
from http import HTTPStatus
from importlib import resources
from typing import Any

import yaml

from omnimarket.nodes.node_llm_delegation_call_effect.models.model_claude_harness_receipt_request import (
    ModelClaudeHarnessReceiptRequest,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_harness_backend_call import (
    HarnessExitCause,
    ModelHarnessRunReceipt,
)

# A result record whose text says the subscription login is limited or absent: the next declared credential
# is tried, or the call is refused by name.
_LOGIN_UNUSABLE_MARKERS = (
    "not logged in",
    "please run /login",
    "usage limit",
    "limit reached",
    "rate limit",
    "session limit",
    "credit balance",
    # OMN-27099, measured 2026-12-16T04:15Z: a pool login whose organization turned off Claude Code on the subscription.
    "disabled claude subscription access",
)


def _answering_model(record: dict[str, Any]) -> str | None:
    """The model the result record reports it ran: its one ``modelUsage`` key, else the heaviest by output."""
    usage = record.get("modelUsage")
    if not isinstance(usage, dict) or not usage:
        return None
    if len(usage) == 1:
        return str(next(iter(usage)))

    def output(name: object) -> int:
        row = usage[name]
        value = row.get("outputTokens") if isinstance(row, dict) else None
        return value if type(value) is int else 0

    return str(max(usage, key=output))


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _result_record(stdout: str) -> dict[str, Any] | None:
    """The ``result`` record of a ``claude -p --output-format json`` run, or ``None``."""
    try:
        loaded = json.loads(stdout)
    except (ValueError, RecursionError):
        return None
    records = loaded if isinstance(loaded, list) else [loaded]
    found = [r for r in records if isinstance(r, dict) and r.get("type") == "result"]
    return found[-1] if found else None


_GLM_RESET_MESSAGE = re.compile(
    r"Usage limit reached for [1-9][0-9]* hours?\. Your limit will reset at "
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})?",
    re.ASCII,
)


@cache
def _glm_window_code() -> str:
    """The node contract names the wire format. Quota policy owns the disposition."""
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_llm_delegation_call_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    block = contract["claude_harness_receipt"]
    if block["handler"]["module"] != __name__:
        raise ValueError("claude_harness_receipt is not bound to this handler")
    code = block["glm_window_code"]
    if not isinstance(code, str) or not code.isascii() or not code.isdecimal():
        raise ValueError(
            "claude_harness_receipt.glm_window_code must be a decimal string"
        )
    return code


# What the command-line program prints for a refused request, read as one anchored form: its prefix, the
# provider's code, the sentence and an optional last bracket holding the provider's request id.
_CLI_REFUSAL = re.compile(
    rf"API Error: Request rejected \({HTTPStatus.TOO_MANY_REQUESTS.value}\) \u00b7 "
    r"\[(?P<code>[0-9]+)\]\[(?P<message>[^\[\]]+)\](?:\[[0-9a-z]+\])?",
    re.ASCII,
)


def _glm_quota_message(result: object, window_code: str) -> str | None:
    """Require a full GLM refusal or Claude API error envelope, never a quoted example."""
    if not isinstance(result, str):
        return None
    message = result.strip()
    if (printed := _CLI_REFUSAL.fullmatch(message)) is not None:
        message = printed["message"]
        if printed["code"] != window_code:
            return None
        return message if _GLM_RESET_MESSAGE.fullmatch(message) else None
    has_code = False
    if message.startswith("API Error: "):
        message = message.removeprefix("API Error: ").removeprefix(
            f"{HTTPStatus.TOO_MANY_REQUESTS.value} "
        )
        if message.startswith("{"):
            try:
                body = json.loads(message)
            except (ValueError, RecursionError):
                return None
            error = body.get("error", body)
            if not isinstance(error, dict) or not isinstance(error.get("message"), str):
                return None
            if "code" in error:
                if str(error["code"]) != window_code:
                    return None
                has_code = True
            message = error["message"]
    prefix = f"[{window_code}]["
    if message.startswith(prefix) and message.endswith("]"):
        message = message.removeprefix(prefix).removesuffix("]")
    elif not has_code:
        return None
    return message if _GLM_RESET_MESSAGE.fullmatch(message) else None


class HandlerClaudeHarnessReceipt:
    """Read one process result without invoking a provider or recording output."""

    def handle(
        self, request: ModelClaudeHarnessReceiptRequest
    ) -> ModelHarnessRunReceipt:
        code = request.exit_code
        wall = request.wall_seconds
        record = _result_record(request.stdout)
        if record is None:
            failed: HarnessExitCause = "process_failed" if code else "invalid_output"
            return ModelHarnessRunReceipt(
                wall_seconds=wall, exit_cause=failed, exit_code=code
            )
        raw_usage = record.get("usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        cost: Decimal | None = None
        reported = record.get("total_cost_usd")
        if isinstance(reported, (int, float, str)) and not isinstance(reported, bool):
            with contextlib.suppress(InvalidOperation, ValueError):
                cost = Decimal(str(reported))
                if not cost.is_finite() or cost < 0:
                    cost = None
        answer = str(record.get("result", ""))
        quota_code = quota_message = None
        if request.glm and record.get("is_error") is True:
            window_code = _glm_window_code()
            quota_message = _glm_quota_message(record.get("result"), window_code)
            if quota_message is not None:
                quota_code = window_code
        cause: HarnessExitCause = "completed"
        if quota_message is not None:
            cause = "provider_quota"
        elif record.get("is_error") and any(
            marker in answer.lower() for marker in _LOGIN_UNUSABLE_MARKERS
        ):
            return ModelHarnessRunReceipt(
                wall_seconds=wall,
                exit_cause="not_logged_in",
                exit_code=code,
                detail="the login is limited or absent",
            )
        elif code:
            cause = "process_failed"
        elif record.get("is_error"):
            cause = "turn_failed"
        elif not answer.strip():
            cause = "invalid_output"
        return ModelHarnessRunReceipt(
            answer=answer if cause == "completed" else "",
            tokens_in=_count(usage.get("input_tokens")),
            tokens_out=_count(usage.get("output_tokens")),
            cost_usd=cost,
            wall_seconds=wall,
            exit_cause=cause,
            exit_code=code,
            model=_answering_model(record),
            quota_code=quota_code,
            quota_message=quota_message,
        )


__all__ = ["HandlerClaudeHarnessReceipt"]
