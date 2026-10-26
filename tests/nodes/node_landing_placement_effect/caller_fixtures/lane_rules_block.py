# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

CONTRACT_STEP = (
    "Before the first push, write contracts/{ticket}.yaml with a dod_evidence entry per "
    "acceptance criterion and, where deploy-gate applies, a falsifiable deploy check scoped "
    "so the hosted runner can run it; the push is refused without it."
)


def contract_step(ticket: str) -> str:
    return CONTRACT_STEP.format(ticket=ticket)


def contract_block(ticket: str) -> str:
    return (
        "Required when this lane may open or push a PR in a repository whose CI runs "
        "repo-evidence / dod-verify or deploy-gate (read its .github/workflows CI config):\n"
        + contract_step(ticket)
    )
