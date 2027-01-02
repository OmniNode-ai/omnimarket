# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25538 AC4: a body with no Lab line naming the head is refused, one with the line is proven.

The change under proof edits a product ``.py`` file, which is never exempt from the Lab line, so the landing proof
gate is run over exactly that file list. Each refusal has a control that admits.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_landing_proof_gate_compute.adapters.policy import (
    load_policy,
)
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    HandlerLandingProofGate,
)
from omnimarket.nodes.node_landing_proof_gate_compute.models.model_proof_gate import (
    EnumProofAnswer,
    EnumProofCode,
    ModelLedgerNotice,
    ModelProofGateRequest,
    ModelProofText,
)

pytestmark = pytest.mark.unit

HEAD = "743a222b9dc9ab6a119cf15cd96845ffbd8b1e95"
FILES = (
    "src/omnimarket/nodes/node_job_log_filler_effect/handlers/handler_job_log_filler.py",
    "tests/nodes/node_job_log_filler_effect/test_job_log_filler.py",
)
LAB_LINE = f"Lab: host h101, lane q-example, sha {HEAD}, command `uv run pytest -q`, exit 0, 12 passed"


class _Proof:
    def __init__(self, body: str) -> None:
        self._body = body

    def read(
        self, repo: str, number: int, base: str, head: str
    ) -> ModelProofText | None:
        return ModelProofText(
            author="change-author",
            is_cross_repository=False,
            body=self._body,
            comments=(),
            files=FILES,
        )


class _Ledger:
    def open_notices(
        self, repo: str, number: int
    ) -> tuple[ModelLedgerNotice, ...] | None:
        return ()


class _PatchIds:
    def patch_id(self, repo: str, base: str, sha: str) -> str | None:
        return sha[:12]


def _run(body: str) -> tuple[EnumProofAnswer, list[EnumProofCode]]:
    result = HandlerLandingProofGate(
        load_policy(), _Proof(body), _Ledger(), _PatchIds()
    ).handle(
        ModelProofGateRequest(repo="omnimarket", number=7333, base="dev", head=HEAD)
    )
    return result.answer, [r.code for r in result.reasons]


def test_ac4_a_body_with_no_lab_line_is_refused() -> None:
    answer, codes = _run("## Summary\n\nThe filler selects draft red jobs.")
    assert answer == EnumProofAnswer.DRAFT
    assert codes == [EnumProofCode.LAB_LINE_MISSING]


def test_ac4_control_a_body_with_a_lab_line_naming_the_head_is_proven() -> None:
    answer, codes = _run(
        f"## Summary\n\nThe filler selects draft red jobs.\n\n{LAB_LINE}"
    )
    assert answer == EnumProofAnswer.PROVEN
    assert codes == []
