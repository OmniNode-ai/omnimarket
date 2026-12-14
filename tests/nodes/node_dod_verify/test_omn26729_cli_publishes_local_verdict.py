# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dod_verify command line publishes a local_done_gate run's verdict on the bus (OMN-26729).

A lab host runs the local Done gate through ``python -m omnimarket.nodes.node_dod_verify``. That path
returned the completed event and dropped it, so the receipt it built reached no store and the hosted
verifier never counted the lab-only item verified. Shape followed: test_local_done_gate_receipt.py.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.handlers.bus_binding.declared_broker_publisher import (
    DeclaredBrokerPublisher,
)
from omnimarket.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify import __main__ as cli
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_contract_subject import (
    ModelDodContractSubject,
)

TICKET = "OMN-26729"
SHA = "a" * 40
ITEM = "dod-omn26729-integration-proof"
VERDICT_TOPIC = "onex.evt.omnimarket.dod-verify-completed.v1"


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool:
        self.sent.append({"topic": topic, "payload": dict(payload)})
        return True


_RECORDER: Any = None


class _Stub:
    contract_subject = ModelDodContractSubject(
        source=EnumDodContractSource.PRODUCT_REPOSITORY,
        repository="OmniNode-ai/omnimarket",
        commit_sha=SHA,
        repo_path=f"contracts/{TICKET}.yaml",
    )
    acceptance_summary = None
    lookup_failure_cause = None
    lookup_failure_code = None

    def collect(self, **_: Any) -> list[ModelEvidenceCheckResult]:
        return [
            ModelEvidenceCheckResult(
                evidence_id=ITEM,
                description="integration proof",
                status=EnumEvidenceCheckStatus.VERIFIED,
            )
        ]


class _Handler(HandlerDodVerify):
    def __init__(self, **kwargs: Any) -> None:
        # the CLI injects the real broker publisher; the test swaps in a recorder
        assert isinstance(kwargs["verdict_publisher"], DeclaredBrokerPublisher)
        super().__init__(verdict_publisher=_RECORDER)

    def _make_collector(self) -> Any:
        return _Stub()


def _run(monkeypatch: pytest.MonkeyPatch, audience: str, *extra: str) -> _Recorder:
    recorder = _Recorder()
    monkeypatch.setattr(cli, "HandlerDodVerify", _Handler)
    monkeypatch.setattr(sys.modules[__name__], "_RECORDER", recorder)
    monkeypatch.delenv("ONEX_EVIDENCE_ROOT", raising=False)
    monkeypatch.setattr(
        "sys.argv",
        ["dod_verify", "--ticket-id", TICKET, "--execution-audience", audience, *extra],
    )
    cli.main()
    return recorder


def test_local_done_gate_run_publishes_its_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _run(monkeypatch, "local_done_gate").sent
    assert [s["topic"] for s in sent] == [VERDICT_TOPIC]
    receipt = sent[0]["payload"]["local_done_gate_receipt"]
    assert (receipt["ticket_id"], receipt["contract_sha"]) == (TICKET, SHA)
    assert [(i["item_id"], i["verdict"]) for i in receipt["items"]] == [
        (ITEM, "VERIFIED")
    ]


def test_hosted_and_dry_runs_publish_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(monkeypatch, "hosted").sent == []
    assert _run(monkeypatch, "local_done_gate", "--dry-run").sent == []


def test_contract_binds_the_handler_that_publishes() -> None:
    contract = yaml.safe_load(
        (Path(cli.__file__).resolve().parent / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    verify = [
        h for h in contract["handler_routing"]["handlers"] if h["operation"] == "verify"
    ]
    assert [(h["handler"]["name"], h["handler"]["module"]) for h in verify] == [
        (
            contract["handler"]["class"],
            contract["handler"]["module"],
        )
    ]
