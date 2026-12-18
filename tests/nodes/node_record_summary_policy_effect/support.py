# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fixtures for the record-summary policy node tests (OMN-27664).

Exemplar: tests/nodes/node_house_routing_overlay_effect/test_omn19186_house_overlay_writer.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from omnimarket.models.record_summary.model_record_summary_policy import (
    ModelRecordSummaryPolicyDocument,
)
from omnimarket.nodes.node_record_summary_policy_effect.handlers.handler_record_summary_policy import (
    HandlerRecordSummaryPolicy,
)
from omnimarket.nodes.node_record_summary_policy_effect.models.model_record_summary_policy_io import (
    ModelRecordSummaryPolicyRequest,
)
from omnimarket.nodes.node_record_summary_policy_effect.models.model_record_summary_policy_ports import (
    ModelRecordSummaryPolicySettings,
    ModelStoredPolicyRow,
    ProtocolBackendClassifier,
    ProtocolClassVerdicts,
    ProtocolRecordSummaryPolicyStore,
    ProtocolSummaryClient,
)

OPERATOR = "test-operator"
PROMOTION = "test-promotion-path"
SAFETY = "test-safety-principal"
LAB_BACKEND = "zz-lab-backend"
CLOUD_BACKEND = "zz-cloud-backend"


class InMemoryStore:
    """The store seam with the real adapter's insert-only revision key."""

    def __init__(self) -> None:
        self.rows: list[ModelStoredPolicyRow] = []
        self.insert_calls = 0

    def latest(self) -> ModelStoredPolicyRow | None:
        return max(self.rows, key=lambda r: r.revision, default=None)

    def insert(self, row: ModelStoredPolicyRow) -> bool:
        self.insert_calls += 1
        if any(r.revision == row.revision for r in self.rows):
            return False
        self.rows.append(row)
        return True


@dataclass
class FakeClient:
    calls: list[tuple[str, str]] = field(default_factory=list)

    def summarize(
        self,
        *,
        backend_id: str,
        strategy: str,
        prompt_sha256: str,
        record_text: str,
        timeout_seconds: int,
    ) -> str:
        self.calls.append((backend_id, prompt_sha256))
        return "summary"


class Classifier:
    def destination_class(self, backend_id: str) -> str:
        return "lab" if backend_id.startswith("zz-lab") else "plan"


class Verdicts:
    def __init__(self, verdict: str = "unmeasured") -> None:
        self.verdict = verdict

    def verdict_for(self, summary_class: str) -> str:
        return self.verdict


def document_dict(
    *,
    rung: str = LAB_BACKEND,
    stage: str = "shadow",
    short: int = 300,
    long: int = 3000,
    environment: str = "dev",
) -> dict[str, object]:
    sha = "a" * 64
    return {
        "environment": environment,
        "revision": 1,
        "total_deadline_seconds": 240,
        "kinds": [
            {
                "name": "zz-kind-structured",
                "summary_class": "record_summary_structured",
                "short_min_chars": short,
                "long_min_chars": long,
                "bands": [
                    {
                        "band": "S",
                        "strategies": [
                            {
                                "strategy": "whole",
                                "effective": True,
                                "prompt_sha256": sha,
                            },
                            {
                                "strategy": "cells_plus_lead",
                                "effective": False,
                                "prompt_sha256": sha,
                            },
                        ],
                    },
                    {
                        "band": "L",
                        "strategies": [
                            {
                                "strategy": "cells_plus_lead",
                                "effective": True,
                                "prompt_sha256": sha,
                            },
                        ],
                    },
                ],
                "rungs": [{"backend_id": rung, "timeout_seconds": 120}],
                "destination_classes": ["lab"],
                "critical_fields": ["outcome"],
            },
            {
                "name": "zz-kind-batch",
                "summary_class": "none",
                "short_min_chars": 300,
                "long_min_chars": 3000,
                "bands": [
                    {
                        "band": "S",
                        "strategies": [{"strategy": "mechanical", "effective": True}],
                    },
                    {
                        "band": "L",
                        "strategies": [{"strategy": "mechanical", "effective": True}],
                    },
                ],
                "rungs": [],
                "destination_classes": [],
                "critical_fields": [],
            },
        ],
        "stages": [{"consumer": "zz-consumer", "stage": stage}],
        "verdict_ref": None,
    }


def document(**kwargs: object) -> ModelRecordSummaryPolicyDocument:
    return ModelRecordSummaryPolicyDocument.model_validate(document_dict(**kwargs))  # type: ignore[arg-type]


class FakeContainer:
    """The slice of ModelONEXContainer the handler uses: get_service by protocol."""

    def __init__(self, services: dict[type, object]) -> None:
        self.services = services

    def get_service(self, key: type) -> object:
        return self.services[key]

    def get_service_optional(self, key: type) -> object | None:
        return self.services.get(key)


def bind_client(h: HandlerRecordSummaryPolicy, client: FakeClient | None) -> None:
    container = h._container  # the fake container above
    assert isinstance(container, FakeContainer)
    if client is None:
        container.services.pop(ProtocolSummaryClient, None)
    else:
        container.services[ProtocolSummaryClient] = client


def handler(
    store: InMemoryStore | None = None, verdict: str = "unmeasured"
) -> tuple[HandlerRecordSummaryPolicy, InMemoryStore]:
    store = store if store is not None else InMemoryStore()
    container = FakeContainer(
        {
            ProtocolRecordSummaryPolicyStore: store,
            ProtocolBackendClassifier: Classifier(),
            ProtocolClassVerdicts: Verdicts(verdict),
            ModelRecordSummaryPolicySettings: ModelRecordSummaryPolicySettings(
                operator_principal=OPERATOR,
                promotion_principal=PROMOTION,
                safety_principal=SAFETY,
                reader_environment="dev",
            ),
        }
    )
    return HandlerRecordSummaryPolicy(container), store  # type: ignore[arg-type]


def write(
    h: HandlerRecordSummaryPolicy,
    doc: ModelRecordSummaryPolicyDocument,
    *,
    principal: str = OPERATOR,
    expected_revision: int = 0,
    verdict_ref: dict[str, str] | None = None,
):  # type: ignore[no-untyped-def]
    return h.handle(
        ModelRecordSummaryPolicyRequest.model_validate(
            {
                "operation": "write",
                "principal": principal,
                "document": doc.model_dump(mode="json"),
                "expected_revision": expected_revision,
                "verdict_ref": verdict_ref,
            }
        )
    )
