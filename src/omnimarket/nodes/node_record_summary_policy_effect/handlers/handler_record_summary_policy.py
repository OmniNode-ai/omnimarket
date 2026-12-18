# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Writer, reader and resolver of the versioned record-summary policy (OMN-27664).

Exemplar: node_house_routing_overlay_effect's HandlerHouseRoutingOverlayWrite
(same store seam, same default DSN, same fail-closed absent-store rule).

* Settings are injected (store, the three principals, the reader's
  environment); this node reads no environment variable. An unset principal
  authorizes nobody and an unset environment reads every document as
  ``wrong_environment``: both fail closed.
* Reader: no stored document means ``policy_absent``: no summaries, never a
  built-in default. A document tagged for another environment reads as
  ``wrong_environment``.
* Writer: one versioned insert with a compare-and-swap on ``expected_revision``
  (the new revision is ``expected_revision + 1``; the store's key on the
  revision turns a lost race into a refusal). Authorized from exactly three
  principals, named by settings: the operator, the promotion path and the
  safety principal. A production target is always refused.
* Lab first, in the writer and again in the resolver: a document whose first
  consumer-facing rung for a class is not a lab backend is refused while the
  class's ``lab_rubric`` verdict is ``pass`` or ``unmeasured``. The resolver
  repeats the check at request time against the current contract and backend
  classification and answers ``refused_lab_first`` before any client call.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, cast

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.routing.routing_tiers_path import resolve_routing_tiers_path
from omnimarket.models.record_summary.model_record_summary_policy import (
    NO_CLASS,
    STAGE_RANK,
    EnumPolicyEnvironment,
    EnumStage,
    ModelRecordSummaryPolicyDocument,
)
from omnimarket.nodes.node_record_summary_policy_effect.models.model_record_summary_policy_io import (
    EnumPolicyOutcome,
    ModelRecordSummaryPolicyReceipt,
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

logger = logging.getLogger(__name__)

#: One logical document stream per store; the table key is the revision.
POLICY_TABLE = "record_summary_policy"
_LAB_DESTINATION = "lab"
#: Verdicts that keep a class lab first (``fail`` is the only release).
_LAB_FIRST_VERDICTS = frozenset({"pass", "unmeasured"})


class RoutingTiersBackendClassifier:
    """Classifies a backend by the tier of ``routing_tiers.yaml`` that lists it.

    The ``local`` tier is the lab. A backend in no tier, or in any other tier,
    is not a lab backend: the conservative answer for a lab-first check.
    """

    def __init__(self, tiers_path: Path | None = None) -> None:
        self._path = tiers_path

    def destination_class(self, backend_id: str) -> str:
        raw = yaml.safe_load(
            (self._path or resolve_routing_tiers_path()).read_text("utf-8")
        )
        for tier in raw["tiers"]:
            if any(m.get("backend_id") == backend_id for m in tier.get("models", ())):
                return _LAB_DESTINATION if tier["name"] == "local" else "plan"
        return "plan"


class ContractClassVerdicts:
    """Reads each class's ``lab_rubric`` verdict from the task-class contract, at request time."""

    def __init__(self, contract_path: Path | None = None) -> None:
        self._path = contract_path

    def verdict_for(self, summary_class: str) -> str:
        path = self._path or (
            Path(__file__).resolve().parents[3]
            / "configs"
            / "task_class_contracts.v1.yaml"
        )
        raw = yaml.safe_load(path.read_text("utf-8"))
        rubric = raw["task_classes"][summary_class].get("lab_rubric") or {}
        return str(rubric.get("verdict", "unmeasured"))


PROTOCOLRECORDSUMMARYPOLICYSTORE_TYPE: type[Any] = ProtocolRecordSummaryPolicyStore
PROTOCOLBACKENDCLASSIFIER_TYPE: type[Any] = ProtocolBackendClassifier
PROTOCOLCLASSVERDICTS_TYPE: type[Any] = ProtocolClassVerdicts
PROTOCOLSUMMARYCLIENT_TYPE: type[Any] = ProtocolSummaryClient


class HandlerRecordSummaryPolicy:
    handler_type = "node_handler"
    handler_category = "effect"

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @property
    def _store(self) -> ProtocolRecordSummaryPolicyStore:
        return cast(
            ProtocolRecordSummaryPolicyStore,
            self._container.get_service(PROTOCOLRECORDSUMMARYPOLICYSTORE_TYPE),
        )

    @property
    def _classifier(self) -> ProtocolBackendClassifier:
        return cast(
            ProtocolBackendClassifier,
            self._container.get_service(PROTOCOLBACKENDCLASSIFIER_TYPE),
        )

    @property
    def _verdicts(self) -> ProtocolClassVerdicts:
        return cast(
            ProtocolClassVerdicts,
            self._container.get_service(PROTOCOLCLASSVERDICTS_TYPE),
        )

    @property
    def _settings(self) -> ModelRecordSummaryPolicySettings:
        return self._container.get_service(ModelRecordSummaryPolicySettings)

    # -- dispatch ---------------------------------------------------------
    def handle(
        self, request: ModelRecordSummaryPolicyRequest
    ) -> ModelRecordSummaryPolicyReceipt:
        if request.operation == "write":
            return self._write(request)
        if request.operation == "read":
            return self._read()
        return self._resolve(request)

    # -- reader -----------------------------------------------------------
    def _current(self) -> tuple[ModelRecordSummaryPolicyDocument, str] | None:
        row = self._store.latest()
        if row is None:
            return None
        doc = ModelRecordSummaryPolicyDocument.model_validate_json(row.document_json)
        return doc.model_copy(update={"revision": row.revision}), row.behavior_hash

    def _read(self) -> ModelRecordSummaryPolicyReceipt:
        current = self._current()
        if current is None:
            return ModelRecordSummaryPolicyReceipt(
                outcome=EnumPolicyOutcome.POLICY_ABSENT,
                detail="no policy document: no summaries",
            )
        doc, stored_hash = current
        if (
            self._settings.reader_environment is None
            or doc.environment.value != self._settings.reader_environment
        ):
            return ModelRecordSummaryPolicyReceipt(
                outcome=EnumPolicyOutcome.WRONG_ENVIRONMENT,
                detail=f"document is tagged {doc.environment.value}; reader is {self._settings.reader_environment}",
            )
        return ModelRecordSummaryPolicyReceipt(
            outcome=EnumPolicyOutcome.POLICY_FOUND,
            revision=doc.revision,
            behavior_hash=stored_hash,
            document=doc,
        )

    # -- lab first --------------------------------------------------------
    def _lab_first_violation(self, doc: ModelRecordSummaryPolicyDocument) -> str | None:
        for kind in doc.kinds:
            if kind.summary_class == NO_CLASS or not kind.rungs:
                continue
            if (
                self._verdicts.verdict_for(kind.summary_class)
                not in _LAB_FIRST_VERDICTS
            ):
                continue
            first = kind.rungs[0].backend_id
            if self._classifier.destination_class(first) != _LAB_DESTINATION:
                return (
                    f"kind {kind.name}: first rung {first!r} is not a lab backend while class "
                    f"{kind.summary_class} is lab first"
                )
        return None

    # -- writer -----------------------------------------------------------
    def _write(
        self, request: ModelRecordSummaryPolicyRequest
    ) -> ModelRecordSummaryPolicyReceipt:
        if self._store is None:
            raise RuntimeError(
                "no policy store injected; a write with nowhere to go must refuse"
            )
        assert request.document is not None
        assert request.principal is not None
        assert request.expected_revision is not None
        doc = request.document
        principal = request.principal
        if principal not in {
            p
            for p in (
                self._settings.operator_principal,
                self._settings.promotion_principal,
                self._settings.safety_principal,
            )
            if p
        }:
            return _refuse(
                EnumPolicyOutcome.REFUSED_UNAUTHORIZED, "principal is not listed"
            )
        if doc.environment is EnumPolicyEnvironment.PROD:
            return _refuse(
                EnumPolicyOutcome.REFUSED_PRODUCTION_TARGET, "production target"
            )
        current = self._current()
        current_revision = current[0].revision if current else 0
        if request.expected_revision != current_revision:
            return _refuse(
                EnumPolicyOutcome.REFUSED_STALE_REVISION,
                f"expected revision {request.expected_revision}, store is at {current_revision}",
            )
        behavior_hash = doc.behavior_hash()
        if principal == self._settings.operator_principal:
            pass
        elif principal == self._settings.promotion_principal:
            ref = request.verdict_ref
            if (
                ref is None
                or not ref.run_id.strip()
                or ref.behavior_hash != behavior_hash
                or ref.kind not in {k.name for k in doc.kinds}
                or ref.scope != doc.environment.value
            ):
                return _refuse(
                    EnumPolicyOutcome.REFUSED_VERDICT_REF,
                    "promotion write needs a verdict reference matching hash, kind, run and scope",
                )
        elif not self._lowers_a_stage_only(
            current[0] if current else None, doc, behavior_hash
        ):
            return _refuse(
                EnumPolicyOutcome.REFUSED_UNAUTHORIZED,
                "the safety principal may only lower a stage and change nothing else",
            )
        violation = self._lab_first_violation(doc)
        if violation is not None:
            return _refuse(EnumPolicyOutcome.REFUSED_LAB_FIRST, violation)
        revision = current_revision + 1
        stored = doc.model_copy(update={"revision": revision})
        inserted = self._store.insert(
            ModelStoredPolicyRow(
                revision=revision,
                behavior_hash=behavior_hash,
                document_json=stored.model_dump_json(),
                written_by=principal,
            )
        )
        if not inserted:
            return _refuse(
                EnumPolicyOutcome.REFUSED_STALE_REVISION,
                f"revision {revision} already exists",
            )
        logger.info(
            "record-summary policy written: revision=%d by=%s", revision, principal
        )
        return ModelRecordSummaryPolicyReceipt(
            outcome=EnumPolicyOutcome.WRITTEN,
            revision=revision,
            behavior_hash=behavior_hash,
            document=stored,
            rows_changed=1,
        )

    @staticmethod
    def _lowers_a_stage_only(
        current: ModelRecordSummaryPolicyDocument | None,
        new: ModelRecordSummaryPolicyDocument,
        new_hash: str,
    ) -> bool:
        if current is None or current.behavior_hash() != new_hash:
            return False
        if (
            current.environment != new.environment
            or current.verdict_ref != new.verdict_ref
        ):
            return False
        before = {s.consumer: s.stage for s in current.stages}
        after = {s.consumer: s.stage for s in new.stages}
        if before.keys() != after.keys():
            return False
        ranks = [(STAGE_RANK[before[c]], STAGE_RANK[after[c]]) for c in before]
        return all(b >= a for b, a in ranks) and any(b > a for b, a in ranks)

    # -- resolver ---------------------------------------------------------
    def _resolve(
        self, request: ModelRecordSummaryPolicyRequest
    ) -> ModelRecordSummaryPolicyReceipt:
        client = self._container.get_service_optional(PROTOCOLSUMMARYCLIENT_TYPE)
        read = self._read()
        if read.document is None:
            return read
        doc = read.document
        assert request.kind is not None
        assert request.consumer is not None
        assert request.record_text is not None
        violation = self._lab_first_violation(doc)
        if violation is not None:
            return ModelRecordSummaryPolicyReceipt(
                outcome=EnumPolicyOutcome.REFUSED_LAB_FIRST,
                detail=violation,
                revision=read.revision,
                behavior_hash=read.behavior_hash,
            )
        kind = doc.kind(request.kind)
        if kind is None:
            return ModelRecordSummaryPolicyReceipt(
                outcome=EnumPolicyOutcome.UNKNOWN_KIND, detail=request.kind
            )
        common = {"revision": read.revision, "behavior_hash": read.behavior_hash}
        if doc.stage_for(request.consumer) is EnumStage.OFF:
            return ModelRecordSummaryPolicyReceipt(
                outcome=EnumPolicyOutcome.STAGE_OFF, **common
            )
        band = kind.band_for_length(len(request.record_text))
        if band is None:
            return ModelRecordSummaryPolicyReceipt(
                outcome=EnumPolicyOutcome.SOURCE_ONLY, **common
            )
        entry = kind.effective_strategy(band)
        if client is None or not kind.rungs:
            return ModelRecordSummaryPolicyReceipt(
                outcome=EnumPolicyOutcome.DISPATCHED
                if kind.rungs
                else EnumPolicyOutcome.SOURCE_ONLY,
                strategy=entry.strategy,
                backend_id=kind.rungs[0].backend_id if kind.rungs else None,
                **common,
            )
        rung = kind.rungs[0]
        client.summarize(
            backend_id=rung.backend_id,
            strategy=entry.strategy,
            prompt_sha256=entry.prompt_sha256 or "",
            record_text=request.record_text,
            timeout_seconds=rung.timeout_seconds,
        )
        return ModelRecordSummaryPolicyReceipt(
            outcome=EnumPolicyOutcome.DISPATCHED,
            strategy=entry.strategy,
            backend_id=rung.backend_id,
            client_calls=1,
            **common,
        )


def _refuse(outcome: EnumPolicyOutcome, detail: str) -> ModelRecordSummaryPolicyReceipt:
    return ModelRecordSummaryPolicyReceipt(
        outcome=outcome, detail=detail, rows_changed=0
    )
