# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the code edit loop reads from one delegate run's receipt (OMN-28279)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from omnimarket.handlers import delegate_receipt_fields as receipt_fields
from omnimarket.handlers import delegate_retry_cause as retry_causes
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.pin_receipt import (
    delegate_terminal,
)


@dataclass(frozen=True)
class DelegateReceipt:
    model: str = ""
    model_revision: str = ""
    backend_id: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    failure: str = ""
    retry_cause: str = ""
    vetoed: bool = False


def read_delegate_receipt(path: Path) -> DelegateReceipt:
    """Read delegate metrics and failure details, tolerating malformed receipts."""

    def block(value: object) -> dict[str, object]:
        return cast("dict[str, object]", value) if isinstance(value, dict) else {}

    try:
        receipt = block(json.loads(path.read_text()))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return DelegateReceipt()
    result = block(block(receipt.get("receipt")).get("result"))
    terminal = delegate_terminal(result)
    metrics = block(terminal.get("metrics"))
    failures = [
        receipt.get("status") if receipt.get("status") != "success" else "",
        receipt.get("terminal_failure_cause"),
        receipt.get("terminal_failure_reason"),
        receipt.get("failure_reason"),
        result.get("error"),
        result.get("runtime_error_type"),
    ]
    null_terminal = "terminal_payload" in result and result["terminal_payload"] is None
    if null_terminal:
        failures.append("terminal_payload is null")
    return DelegateReceipt(
        model=str(receipt.get("model") or ""),
        backend_id=str(receipt.get("backend_id") or ""),
        model_revision=receipt_fields.model_revision(
            receipt, result, terminal, metrics
        ),
        tokens_in=receipt_fields.tokens(metrics.get("input_tokens")),
        tokens_out=receipt_fields.tokens(metrics.get("output_tokens")),
        failure="; ".join(
            text
            for value in failures
            if value and (text := " ".join(str(value).split()))
        ),
        retry_cause=retry_causes.delegate_retry_cause(receipt, null_terminal),
        vetoed=receipt.get("terminal_failure_reason") == "quality_veto",
    )


__all__ = ["DelegateReceipt", "read_delegate_receipt"]
