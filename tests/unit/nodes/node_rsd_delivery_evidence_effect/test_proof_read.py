# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The proof port asks once at a full revision and distinguishes refusal from silence."""

import pytest
from pydantic import BaseModel

from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    ProofRead,
)

pytestmark = pytest.mark.unit


class _Request(BaseModel):
    repo: str
    number: int
    head: str
    base: str
    check_ledger: bool = False


class _Result(BaseModel):
    answer: str
    reasons: tuple[dict[str, str], ...] = ()
    ledger_checked: bool = True
    proof: str = ""
    exempt: str = ""


def test_proof_gate_binds_actual_head_and_preserves_refusal_without_body() -> None:
    calls: list[_Request] = []

    def gate(request: _Request) -> _Result:
        calls.append(request)
        return _Result(
            answer="DRAFT",
            reasons=({"code": "lab_run_failed", "detail": "example-only"},),
        )

    reader = ProofRead(_Request, gate)
    reply = reader.read("owner/repo", 17, "dev", "a" * 40)
    assert calls == [
        _Request(
            repo="owner/repo", number=17, base="dev", head="a" * 40, check_ledger=True
        )
    ]
    assert reply.answer == "DRAFT"
    assert reply.reasons[0].code == "lab_run_failed"
    assert "example-only" not in reply.model_dump_json()
    with pytest.raises(ValueError, match="incomplete_proof_subject"):
        reader.read("owner/repo", 17, "dev", "a" * 7)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "reply",
    [
        _Result(answer="PROVEN", proof="head", ledger_checked=False),
        _Result(answer="PROVEN"),
        _Result(answer="PROVEN", proof="head", reasons=({"code": "do_not_land"},)),
        _Result(answer="DRAFT", reasons=({"code": "proof_unreadable"},)),
        _Result(answer="DRAFT"),
    ],
)
def test_no_unsupported_verdict(reply: _Result) -> None:
    with pytest.raises(ValueError, match="proof_"):
        ProofRead(_Request, lambda _: reply).read("owner/repo", 17, "dev", "a" * 40)
