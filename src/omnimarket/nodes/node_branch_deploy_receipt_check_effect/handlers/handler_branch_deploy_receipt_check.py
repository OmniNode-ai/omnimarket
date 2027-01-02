# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Refuse a dev runtime change whose hand-off names no branch-deploy receipt at its exact head.

Operator ruling 2026-12-01T12:12:45Z: a dev runtime fix is deployed from its branch, not after it merges.
The receipt is the line the branch deploy entry prints, pasted into the hand-off:
``Branch-deploy: head=<40 hex> receipt=<correlation id> outcome=deployed``.
"""

from __future__ import annotations

import re

from ..models.model_branch_deploy_receipt_check import (
    ModelBranchDeployReceiptCheckRequest,
    ModelBranchDeployReceiptCheckResult,
)

_RECEIPT_RE = re.compile(
    r"^\s*Branch-deploy:\s*head=(\S+)\s+receipt=([0-9a-f-]{36})\s+outcome=(\S*)\s*$",
    re.MULTILINE,
)

_RUNTIME_ROOTS = frozenset({"Dockerfile.runtime", "Dockerfile.projection"})
_SRC_PREFIX = "src/omnimarket/"


def _is_runtime_path(path: str) -> bool:
    """Return True when *path* is a dev runtime path."""
    if path in _RUNTIME_ROOTS:
        return True
    return (
        path.startswith(_SRC_PREFIX)
        and not path.endswith(".md")
        and "/tests/" not in path
    )


class HandlerBranchDeployReceiptCheck:
    """Admit a PR only when a branch-deploy receipt covers the exact head SHA."""

    def handle(
        self, request: ModelBranchDeployReceiptCheckRequest
    ) -> ModelBranchDeployReceiptCheckResult:
        runtime_paths = [p for p in request.changed_files if _is_runtime_path(p)]

        # No runtime paths changed — admit unconditionally.
        if not runtime_paths:
            return ModelBranchDeployReceiptCheckResult(
                admitted=True,
                exit_code=0,
                output_lines=("no runtime path changed",),
            )

        # Collect all receipt lines from hand-off texts.
        all_receipts: list[tuple[str, str, str]] = []
        for text in request.hand_off_texts:
            for m in _RECEIPT_RE.finditer(text):
                all_receipts.append((m.group(1), m.group(2), m.group(3)))

        # Check for an exact match: 40-hex head and outcome == "deployed".
        head_sha = request.head_sha
        for head, _receipt, outcome in all_receipts:
            if head == head_sha and len(head) == 40 and outcome == "deployed":
                return ModelBranchDeployReceiptCheckResult(
                    admitted=True,
                    exit_code=0,
                    output_lines=("branch-deploy receipt verified",),
                )

        # --- Refuse ---
        output_lines: list[str] = []

        if not all_receipts:
            output_lines.append(
                f"dev runtime change names no branch-deploy receipt at head {head_sha}"
            )
        else:
            found_parts = [f"head={h} outcome={o}" for h, _r, o in all_receipts]
            output_lines.append(
                "branch-deploy receipt does not cover head "
                f"{head_sha}: found {', '.join(found_parts)}"
            )

        # List runtime paths changed (first 5).
        shown = runtime_paths[:5]
        output_lines.append(f"runtime paths changed: {', '.join(shown)}")

        # Last line: instructions for the author.
        output_lines.append(
            f"run python -m omnimarket.nodes.node_branch_deploy_orchestrator "
            f"--repo omnimarket --pr <n> --head-sha {head_sha} and paste its line as: "
            f"Branch-deploy: head=<sha> receipt=<correlation_id> outcome=deployed"
        )

        return ModelBranchDeployReceiptCheckResult(
            admitted=False,
            exit_code=1,
            output_lines=tuple(output_lines),
        )
